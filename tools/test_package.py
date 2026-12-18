"""Regression tests for tools/package_skill.py (stdlib unittest, no deps)."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import package_skill as skill


class PackageTripleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ.get("WISH_DEV_RUNTIME_ROOT"))
        self.out = Path(self.tmp.name) / "wish-dev-test.zip"

    def tearDown(self):
        self.tmp.cleanup()

    def test_triple_matches_and_stays_lf(self):
        files = skill.resources()
        meta = skill.validate(files)
        result = skill.package(files, meta, self.out)
        manifest = json.loads((self.out.parent / result["manifest"]).read_text(encoding="utf-8"))
        checksum = (self.out.parent / result["checksum"]).read_text(encoding="utf-8")
        self.assertEqual(result["sha256"], manifest["sha256"])
        self.assertIn(result["sha256"], checksum)
        self.assertEqual(len(manifest["files"]), len(files))
        self.assertTrue(all(name.startswith("wish-dev/") for name in manifest["files"]))
        self.assertTrue(all(":" not in name and not name.startswith("/")
                            for name in manifest["files"]))
        with zipfile.ZipFile(self.out) as archive:
            self.assertEqual(sorted(archive.namelist()), sorted(manifest["files"]))
            self.assertNotIn(b"\r\n", archive.read("wish-dev/SKILL.md"))
        for name in (result["manifest"], result["checksum"]):
            self.assertNotIn(b"\r\n", (self.out.parent / name).read_bytes())


class LineEndingTest(unittest.TestCase):
    def test_crlf_resource_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get("WISH_DEV_RUNTIME_ROOT")) as tmp:
            root = Path(tmp)
            manifest = root / "SKILL.md"
            manifest.write_bytes(b"---\r\nname: x\r\ndescription: y\r\n"
                                  b"metadata:\r\n  version: \"1.0.0\"\r\n---\r\n")
            original, skill.ROOT = skill.ROOT, root
            try:
                with self.assertRaises(ValueError) as caught:
                    skill.validate([manifest])
            finally:
                skill.ROOT = original
            self.assertIn("CRLF", str(caught.exception))


class FrontmatterPositionTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.multiple(skill, contract_gaps=mock.DEFAULT, version_drift=mock.DEFAULT)
        mocked = patcher.start()
        mocked["contract_gaps"].return_value = []
        mocked["version_drift"].return_value = []
        self.addCleanup(patcher.stop)

    def quality(self, manifest):
        return skill.skill_quality(manifest)["dimensions"]

    def test_top_level_fields_pass(self):
        dims = self.quality('---\nname: x\ndescription: y\nlicense: "Proprietary"\n'
                            'compatibility: "host"\nmetadata:\n  version: "1.0.0"\n---\n')
        self.assertEqual(dims["license"], "PASS")
        self.assertEqual(dims["crossPlatform"], "PASS")

    def test_nested_fields_are_not_top_level(self):
        dims = self.quality('---\nname: x\ndescription: y\nmetadata:\n'
                            '  license: "Proprietary"\n  compatibility: "host"\n---\n')
        self.assertEqual(dims["license"], "WEAK")
        self.assertEqual(dims["crossPlatform"], "WEAK")


class PublishBoundaryTest(unittest.TestCase):
    """Logs, caches, archives and unknown types must never be packaged."""

    def with_root(self, files):
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get("WISH_DEV_RUNTIME_ROOT"))
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for name, body in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8", newline="\n")
        original = skill.ROOT
        skill.ROOT = root
        self.addCleanup(setattr, skill, "ROOT", original)
        return root

    def packaged(self, files):
        root = self.with_root(files)
        return sorted(path.relative_to(root).as_posix() for path in skill.resources())

    def test_log_file_blocks_packaging(self):
        with self.assertRaises(ValueError) as caught:
            self.packaged({"SKILL.md": "x", "references/guide.md": "x",
                           "references/debug.log": "x"})
        self.assertIn("references/debug.log", str(caught.exception))

    def test_archive_and_unknown_types_are_blocked(self):
        with self.assertRaises(ValueError) as caught:
            self.packaged({"SKILL.md": "x", "references/old.zip": "x",
                           "references/raw.dat": "x"})
        message = str(caught.exception)
        self.assertIn("references/old.zip", message)
        self.assertIn("references/raw.dat", message)

    def test_blocked_directory_names_as_files_are_refused_not_dropped(self):
        for name in ("references/dist", "references/.git"):
            with self.subTest(name=name):
                with self.assertRaises(ValueError) as caught:
                    self.packaged({"SKILL.md": "x", name: "x"})
                self.assertIn(name, str(caught.exception))

    def test_cache_directories_are_ignored_and_assets_kept(self):
        files = {
            "SKILL.md": "x",
            "references/guide.md": "x",
            "scripts/run.mjs": "x",
            "assets/logo.png": "x",
            "references/__pycache__/cached.cpython-313.pyc": "x",
        }
        self.assertEqual(self.packaged(files),
                         ["SKILL.md", "assets/logo.png", "references/guide.md", "scripts/run.mjs"])

    def test_dot_files_are_rejected_instead_of_silently_dropped(self):
        with self.assertRaises(ValueError) as caught:
            self.packaged({"SKILL.md": "x", "scripts/.hidden": "x"})
        self.assertIn("scripts/.hidden", str(caught.exception))


class FrontmatterSyntaxTest(unittest.TestCase):
    """A missing field must not pass just because a few regexes still match."""

    HEAD = ('---\nname: wish-dev\ndescription: 用于测试的前置元数据\n'
            'license: "Proprietary"\ncompatibility: "host"\nmetadata:\n  version: "1.0.0"\n')

    def manifest_root(self, body):
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get("WISH_DEV_RUNTIME_ROOT"))
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "SKILL.md").write_text(body, encoding="utf-8", newline="\n")
        original = skill.ROOT
        skill.ROOT = root
        self.addCleanup(setattr, skill, "ROOT", original)
        return root

    def validated(self, body):
        root = self.manifest_root(body)
        return skill.validate([root / "SKILL.md"])

    def test_supported_frontmatter_is_accepted(self):
        result = self.validated(self.HEAD + "---\n\n# skill\n")
        self.assertEqual(result["name"], "wish-dev")
        self.assertEqual(result["version"], "1.0.0")

    def test_unclosed_flow_collection_is_rejected(self):
        with self.assertRaises(ValueError) as caught:
            self.validated(self.HEAD + "broken: [\n---\n")
        self.assertIn("unsupported YAML syntax", str(caught.exception))

    def test_duplicate_name_is_rejected(self):
        with self.assertRaises(ValueError) as caught:
            self.validated('---\nname: wish-dev\nname: wish-dev\ndescription: y\n'
                           'metadata:\n  version: "1.0.0"\n---\n')
        self.assertIn("duplicate key", str(caught.exception))

    def test_duplicate_version_is_rejected(self):
        with self.assertRaises(ValueError) as caught:
            self.validated('---\nname: wish-dev\ndescription: y\nmetadata:\n'
                           '  version: "1.0.0"\n  version: "1.0.1"\n---\n')
        self.assertIn("duplicate key", str(caught.exception))

    def test_version_must_be_nested_under_metadata(self):
        with self.assertRaises(ValueError) as caught:
            self.validated('---\nname: wish-dev\ndescription: y\nversion: "1.0.0"\n'
                           'metadata:\n  language: zh\n---\n')
        self.assertIn("nested under metadata", str(caught.exception))

    def test_unquoted_version_is_rejected(self):
        with self.assertRaises(ValueError) as caught:
            self.validated('---\nname: wish-dev\ndescription: y\nmetadata:\n'
                           '  version: 1.0.0\n---\n')
        self.assertIn("must be quoted", str(caught.exception))

    def test_unclosed_quote_and_tab_are_rejected(self):
        with self.assertRaises(ValueError):
            self.validated(self.HEAD + 'broken: "oops\n---\n')
        with self.assertRaises(ValueError):
            self.validated('---\nname: wish-dev\ndescription:\ty\n---\n')


    def test_ambiguous_plain_scalars_are_rejected(self):
        for value in ('hello: world', '- item', 'true', 'null', '123', '1.5', '~', '#comment'):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.validated('---\nname: wish-dev\ndescription: ' + value
                                   + '\nmetadata:\n  version: "1.0.0"\n---\n')

    def test_unknown_escape_in_double_quotes_is_rejected(self):
        with self.assertRaises(ValueError) as caught:
            self.validated('---\nname: wish-dev\ndescription: "bad\\q"\n'
                           'metadata:\n  version: "1.0.0"\n---\n')
        self.assertIn('escape', str(caught.exception).lower())

    def test_dangling_escape_is_rejected(self):
        with self.assertRaises(ValueError):
            self.validated('---\nname: wish-dev\ndescription: "ends with \\"\n'
                           'metadata:\n  version: "1.0.0"\n---\n')

    def test_quoted_values_with_colons_and_escapes_are_accepted(self):
        for value in ('"hello: world"', '"line\\nbreak"', "'it''s fine'", "'a: b'"):
            with self.subTest(value=value):
                result = self.validated('---\nname: wish-dev\ndescription: ' + value
                                        + '\nmetadata:\n  version: "1.0.0"\n---\n')
                self.assertEqual(result['name'], 'wish-dev')

    def test_typed_plain_version_is_rejected_as_ambiguous(self):
        with self.assertRaises(ValueError) as caught:
            self.validated('---\nname: wish-dev\ndescription: y\nmetadata:\n  version: true\n---\n')
        self.assertIn('non-string YAML type', str(caught.exception))


class TextResourceValidationTest(unittest.TestCase):
    """Suffix case must not change which checks a resource receives."""

    HEAD = ('---\nname: wish-dev\ndescription: 用于测试的前置元数据\n'
            'license: "Proprietary"\ncompatibility: "host"\nmetadata:\n  version: "1.0.0"\n---\n')

    def validate_with(self, files):
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get("WISH_DEV_RUNTIME_ROOT"))
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "SKILL.md").write_text(self.HEAD, encoding="utf-8", newline="\n")
        for name, body in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)
        original = skill.ROOT
        skill.ROOT = root
        self.addCleanup(setattr, skill, "ROOT", original)
        return skill.validate([root / "SKILL.md"] + [root / name for name in files])

    def test_uppercase_markdown_is_still_text_checked(self):
        with self.assertRaises(ValueError) as caught:
            self.validate_with({"references/Guide.MD": b"# Guide\r\n"})
        self.assertIn("CRLF", str(caught.exception))

    def test_uppercase_python_is_still_parsed(self):
        with self.assertRaises(SyntaxError):
            self.validate_with({"scripts/bad.PY": b"def f(:\n"})

    def test_svg_line_endings_are_checked(self):
        with self.assertRaises(ValueError) as caught:
            self.validate_with({"assets/logo.svg": b"<svg>\r\n</svg>\r\n"})
        self.assertIn("CRLF", str(caught.exception))

    def test_example_and_scheme_links_are_not_packaged_references(self):
        body = ("[mail](mailto:a@b.c)\n\n[up](#top)\n\n```\n[x](scripts/none.mjs)\n"
                "[g](guide.md)\n```\n\n[guide](guide.md)\n")
        result = self.validate_with({"references/notes.md": body.encode(),
                                     "references/guide.md": b"# g\n"})
        # The broken example is ignored; a fenced reference to a packaged file still counts.
        self.assertEqual(result["internal_links_checked"], 2)

    def test_link_title_and_angle_brackets_resolve_to_the_packaged_file(self):
        body = ('[a](<guide.md>)\n'
                '[b](guide.md "说明")\n'
                "[c](<guide.md> 'note')\n")
        result = self.validate_with({"references/notes.md": body.encode(),
                                     "references/guide.md": b"# g\n"})
        self.assertEqual(result["internal_links_checked"], 3)

    def test_title_outside_brackets_and_tab_separated_title_resolve(self):
        body = ('[a](<guide.md> "outer title")\n'
                '[b](guide.md\t"tab title")\n')
        result = self.validate_with({"references/notes.md": body.encode(),
                                     "references/guide.md": b"# g\n"})
        self.assertEqual(result["internal_links_checked"], 2)

    def test_text_inside_angle_brackets_is_the_entire_destination(self):
        # Quotes inside <...> are path characters, NOT a Markdown title. The old
        # positive fixture wrongly accepted guide.md as a prefix of a missing file.
        for target in ('guide.md "inner title"', 'guide.md missing.md'):
            with self.subTest(target=target):
                with self.assertRaisesRegex(ValueError, "Missing packaged reference"):
                    self.validate_with({"references/notes.md":
                                        ('[a](<' + target + '>)\n').encode(),
                                        "references/guide.md": b"# prefix\n"})

    def test_angle_destination_preserves_spaces_and_quotes(self):
        cases = [('guide notes.md', 'guide notes.md'),
                 ("guide 'notes'.md", "guide 'notes'.md")]
        # Single quotes are legal Windows filename characters; double quotes are
        # tested above as a missing whole target (Windows cannot create that file).
        for target, filename in cases:
            with self.subTest(target=target):
                result = self.validate_with({"references/notes.md":
                                             ('[x](<' + target + '>)').encode(),
                                             "references/" + filename: b"# good\n"})
                self.assertEqual(result["internal_links_checked"], 1)

    def test_balanced_parentheses_and_markdown_escapes(self):
        cases = [('guide(v1).md', 'guide(v1).md'),
                 ('guide(a(b(c))).md', 'guide(a(b(c))).md'),
                 (r'guide\(v1\).md', 'guide(v1).md'),
                 (r'guide\#name.md', 'guide')]
        # A literal # must be URL encoded to remain part of a URL path; a
        # Markdown backslash removes markup escaping, not URL fragment semantics.
        for target, filename in cases:
            with self.subTest(target=target):
                result = self.validate_with({"references/notes.md":
                                             ('[x](' + target + ')').encode(),
                                             "references/" + filename: b"# good\n"})
                self.assertEqual(result["internal_links_checked"], 1)

    def test_balanced_target_cannot_pass_by_existing_prefix(self):
        with self.assertRaisesRegex(ValueError, "Missing packaged reference"):
            self.validate_with({"references/notes.md": b"[x](guide.md(v1).md)",
                                "references/guide.md(v1": b"# wrong prefix\n"})

    def test_url_decoding_happens_once_before_resolving(self):
        cases = [('guide%20notes.md', 'guide notes.md'),
                 ('%67uide.md', 'guide.md'),
                 ('guide%23notes.md', 'guide#notes.md'),
                 ('guide%25notes.md', 'guide%notes.md'),
                 ('%2567uide.md', '%67uide.md')]
        for target, filename in cases:
            with self.subTest(target=target):
                result = self.validate_with({"references/notes.md":
                                             ('[x](' + target + ')').encode(),
                                             "references/" + filename: b"# good\n"})
                self.assertEqual(result["internal_links_checked"], 1)

    def test_encoded_literal_cannot_substitute_for_decoded_target(self):
        with self.assertRaisesRegex(ValueError, "Missing packaged reference"):
            self.validate_with({"references/notes.md": b"[x](%67uide.md)",
                                "references/%67uide.md": b"# wrong\n"})

    def test_encoded_parent_segments_cannot_escape_the_skill(self):
        with self.assertRaisesRegex(ValueError, "Reference leaves skill"):
            self.validate_with({"references/notes.md":
                                b"[x](%2e%2e/%2e%2e/secret.md)",
                                "references/%2e%2e/%2e%2e/secret.md": b"# literal\n"})

    def test_reference_style_links_are_explicitly_refused(self):
        for body in ('[x][missing]\n\n[missing]: absent.md',
                     '[x][]', '[x][missing]', '[id]: absent.md',
                     '[x]\n\n[id]: guide.md',
                     '[x][id]\n\n[id]: guide.md'):
            with self.subTest(body=body):
                with self.assertRaisesRegex(ValueError, "reference-style"):
                    self.validate_with({"references/notes.md": body.encode(),
                                        "references/guide.md": b"# good\n"})

    def test_malformed_links_never_count_as_valid_prefixes(self):
        for target in ('<guide.md', 'guide.md "unterminated',
                       'guide.md unexpected', '<guide.md>junk',
                       'guide.md(v1', '<guide.md "title"> "open'):
            with self.subTest(target=target):
                with self.assertRaises(ValueError):
                    self.validate_with({"references/notes.md":
                                        ('[x](' + target + ')').encode(),
                                        "references/guide.md": b"# prefix\n"})

    def test_example_semantics_and_escaped_link_openers_are_preserved(self):
        body = ('<!-- [x](guide(v1).md) [x](missing.md) -->\n'
                '```\n[x](guide%20notes.md) [x](missing.md)\n```\n'
                r'\[x](missing.md)' + '\n' + r'[x]\(missing.md)' + '\n')
        result = self.validate_with({"references/notes.md": body.encode(),
                                     "references/guide(v1).md": b"# good\n",
                                     "references/guide notes.md": b"# good\n"})
        self.assertEqual(result["internal_links_checked"], 2)

    def test_inline_code_references_are_examples_not_unsupported_prose(self):
        body = ('`[id]: missing.md` and ``[x][id]``; [ordinary] text.\n'
                '`[x](guide.md)` `[x](missing.md)`\n')
        result = self.validate_with({"references/notes.md": body.encode(),
                                     "references/guide.md": b"# good\n"})
        self.assertEqual(result["internal_links_checked"], 1)

    def test_inline_code_can_wrap_within_one_paragraph(self):
        body = b"`sample\n[x](missing.md) [x](guide.md) [x][id]`\n"
        result = self.validate_with({"references/notes.md": body,
                                     "references/guide.md": b"# good\n"})
        self.assertEqual(result["internal_links_checked"], 1)

    def test_only_ordered_one_interrupts_a_multiline_code_paragraph(self):
        for marker in ("2.", "2)"):
            with self.subTest(continuation=marker):
                body = ("`sample\n" + marker + " not-an-interruption\n"
                        "[x](missing.md) [x](guide.md) [x][id]`\n")
                result = self.validate_with({"references/notes.md": body.encode(),
                                             "references/guide.md": b"# good\n"})
                self.assertEqual(result["internal_links_checked"], 1)
        for marker in ("1.", "1)"):
            for link in ("[x](missing.md)", "[x][id]"):
                with self.subTest(interruption=marker, link=link):
                    body = "`sample\n" + marker + " new-list\n" + link + "`\n"
                    with self.assertRaises(ValueError):
                        self.validate_with({"references/notes.md": body.encode()})

    def test_indented_code_keeps_example_counting_semantics(self):
        for indent in ("    ", "\t"):
            with self.subTest(indent=indent):
                body = (indent + "[x][id]\n" + indent + "[x](missing.md)\n"
                        + indent + "[x](guide.md)\n")
                result = self.validate_with({"references/notes.md": body.encode(),
                                             "references/guide.md": b"# good\n"})
                self.assertEqual(result["internal_links_checked"], 1)

    def test_fence_closer_requires_only_trailing_whitespace(self):
        for fence in ("```", "~~~"):
            with self.subTest(fence=fence):
                body = (fence + "\n" + fence + "not-a-close\n[x][id]\n"
                        "[x](missing.md) [x](guide.md)\n" + fence + "\n")
                result = self.validate_with({"references/notes.md": body.encode(),
                                             "references/guide.md": b"# good\n"})
                self.assertEqual(result["internal_links_checked"], 1)

    def test_midparagraph_bracket_colon_is_ordinary_text(self):
        result = self.validate_with({"references/notes.md":
                                     b"Status [ok]: proceed with next step.\n"})
        self.assertEqual(result["internal_links_checked"], 0)

    def test_code_boundaries_do_not_mask_real_prose_links(self):
        for body in ("Paragraph\n    [x](missing.md)\n",
                     "```\nexample\n```  \n[x][id]\n",
                     "~~~\nexample\n~~~~\t\n[x][id]\n",
                     "   [id]: missing.md\n",
                     "`unclosed\n\n[x](missing.md)\n\n`another paragraph",
                     "`unclosed\n\n[x][id]\n\n`another paragraph",
                     "`unclosed\n# Heading\n[x](missing.md)\n`next",
                     "`unclosed\n- list\n[x](missing.md)\n`next",
                     "`unclosed\n> quote\n[x](missing.md)\n`next",
                     "`unclosed\n---\n[x](missing.md)\n`next",
                     "`unclosed\n===\n[x](missing.md)\n`next"):
            with self.subTest(body=body):
                with self.assertRaises(ValueError):
                    self.validate_with({"references/notes.md": body.encode()})

    def test_invalid_encoded_example_target_is_not_counted_or_fatal(self):
        body = b"<!-- [x](%ff.md) [x](%00.md) -->\n```\n[x](%ff.md)\n```\n"
        result = self.validate_with({"references/notes.md": body})
        self.assertEqual(result["internal_links_checked"], 0)

    def test_invalid_encoded_prose_target_is_fatal(self):
        with self.assertRaisesRegex(ValueError, "Invalid link destination"):
            self.validate_with({"references/notes.md": b"[x](%ff.md)\n"})

    def test_missing_link_with_inner_title_is_still_rejected(self):
        with self.assertRaises(ValueError) as caught:
            self.validate_with({"references/notes.md":
                                b'[gone](<missing.md "t">)\n',
                                "references/guide.md": b"# g\n"})
        self.assertIn("Missing packaged reference", str(caught.exception))

    def test_missing_relative_link_is_still_rejected(self):
        with self.assertRaises(ValueError) as caught:
            self.validate_with({"references/notes.md": b"[gone](scripts/none.mjs)\n"})
        self.assertIn("Missing packaged reference", str(caught.exception))

    def test_missing_link_error_keeps_original_target(self):
        with self.assertRaises(ValueError) as caught:
            self.validate_with({"references/notes.md":
                                b'[gone](missing.md "t")\n'})
        message = str(caught.exception)
        self.assertIn("Missing packaged reference", message)
        self.assertIn('missing.md "t"', message)


class MaskPrecisionTest(unittest.TestCase):
    """Masking must preserve offsets, honor inline-code/comment precedence, and end
    fenced blocks with their enclosing container without losing the container state."""

    HEAD = TextResourceValidationTest.HEAD

    def validate_with(self, files):
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get("WISH_DEV_RUNTIME_ROOT"))
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "SKILL.md").write_text(self.HEAD, encoding="utf-8", newline="\n")
        for name, body in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)
        original = skill.ROOT
        skill.ROOT = root
        self.addCleanup(setattr, skill, "ROOT", original)
        return skill.validate([root / "SKILL.md"] + [root / name for name in files])

    def check(self, body):
        return self.validate_with({"references/notes.md": body.encode("utf-8")})

    def test_multiline_comments_preserve_exact_source_lengths(self):
        for body in (
            "before <!-- open\nstill comment\nclose --> after [x](missing.md)\n",
            "> before <!-- open\n> still\n> close --> [x](guide.md)\n",
        ):
            with self.subTest(body=body):
                masked = skill.masked_markdown(body)
                self.assertEqual(len(masked), len(body))
                self.assertEqual([len(line) for line in masked.split("\n")],
                                 [len(line) for line in body.split("\n")])

    def test_comment_after_inline_code_does_not_hide_the_following_link(self):
        with self.assertRaisesRegex(ValueError, "Missing packaged reference"):
            self.check("`<!--` [gone](missing.md)\n")

    def test_comment_markers_inside_a_multiline_code_span_are_literal(self):
        with self.assertRaisesRegex(ValueError, "Missing packaged reference"):
            self.check("`code\n<!--\nstill` [gone](missing.md)\n")

    def test_unclosed_inline_code_does_not_protect_a_later_comment(self):
        with self.assertRaisesRegex(ValueError, "Missing packaged reference"):
            self.check("`open\n<!-- comment -->\n[gone](missing.md)\n")

    def test_lazy_blockquote_code_span_stays_masked(self):
        result = self.check("> `code\ncontinued [example](missing.md)`\n")
        self.assertEqual(result["internal_links_checked"], 0)

    def test_inline_code_inside_blockquote_continuation_is_example(self):
        body = "> use `sample\n> [x](missing.md)` [g](guide.md)\n"
        result = self.validate_with({
            "references/notes.md": body.encode("utf-8"),
            "references/guide.md": b"# guide\n",
        })
        self.assertEqual(result["internal_links_checked"], 1)

    def test_tab_indentation_after_a_quote_keeps_full_line_columns(self):
        with self.assertRaisesRegex(ValueError, "Missing packaged reference"):
            self.check("> item\n\n> \t[missing](missing.md)\n")
        result = self.check("> item\n\n> \t  [example](missing.md)\n")
        self.assertEqual(result["internal_links_checked"], 0)

    def test_inline_code_cannot_cross_a_fenced_block_boundary(self):
        with self.assertRaisesRegex(ValueError, "Missing packaged reference"):
            self.check("`open\n```\ncode\n```\n[x](missing.md)\n")

    def test_inline_code_cannot_cross_a_blank_line_inside_a_quote(self):
        with self.assertRaisesRegex(ValueError, "Missing packaged reference"):
            self.check("> `open\n>\n> [x](missing.md)`\n")

    def test_sibling_list_marker_exits_a_quoted_list_fence(self):
        # `> -` after `> - ~~~` is a new list marker outside the fenced code
        # block, so its link must be checked rather than treated as an example.
        with self.assertRaisesRegex(ValueError, "Missing packaged reference"):
            self.check("> - ~~~\n> - [x](missing.md)\n> ~~~\n")

    def test_fenced_blocks_end_when_their_container_closes(self):
        bodies = (
            "> ```\n> code\n[x](missing.md)\n",
            "- ```\n  code\n[x](missing.md)\n",
            "> > ```\n> > code\n> [x](missing.md)\n",
            "> ```\n> code\n\n> [x](missing.md)\n",
        )
        for body in bodies:
            with self.subTest(body=body):
                with self.assertRaisesRegex(ValueError, "Missing packaged reference"):
                    self.check(body)

    def test_fence_close_restores_the_surrounding_list_container(self):
        with self.assertRaisesRegex(ValueError, "Missing packaged reference"):
            self.check("- ```\n  code\n  ```\n\n    [x](missing.md)\n")
        result = self.check("- ```\n  code\n  ```\n\n      [example](missing.md)\n")
        self.assertEqual(result["internal_links_checked"], 0)

    def test_thematic_break_ends_a_paragraph_before_indented_code(self):
        result = self.check("段落\n- - -\n    [x](missing.md)\n")
        self.assertEqual(result["internal_links_checked"], 0)

    def test_setext_underline_ends_a_paragraph_before_indented_code(self):
        result = self.check("标题\n=====\n    [x](missing.md)\n")
        self.assertEqual(result["internal_links_checked"], 0)

    def test_empty_list_marker_does_not_interrupt_a_paragraph(self):
        with self.assertRaisesRegex(ValueError, "Missing packaged reference"):
            self.check("段落\n*\n    [x](missing.md)\n")

    def test_blank_line_closes_an_empty_list_item(self):
        result = self.check("-\n\n    [example](missing.md)\n")
        self.assertEqual(result["internal_links_checked"], 0)

    def test_comment_only_list_item_is_not_empty_for_a_following_indented_link(self):
        with self.assertRaisesRegex(ValueError, "Missing packaged reference"):
            self.check("- <!-- c -->\n\n    [missing](missing.md)\n")

    def test_multiline_comment_in_list_item_keeps_container_for_indented_link(self):
        bodies = (
            "> - <!-- open\n>   -->\n>     [missing](missing.md)\n",
            "> - <!-- open\n>   --> text\n>     [missing](missing.md)\n",
        )
        for body in bodies:
            with self.subTest(body=body):
                masked = skill.masked_markdown(body)
                if "--> text" in body:
                    self.assertEqual(masked.split("\n")[1].strip(), "text")
                with self.assertRaisesRegex(ValueError, "Missing packaged reference"):
                    self.check(body)


class VersionDriftTest(unittest.TestCase):
    """Every advertised current version is compared, not only the first line."""

    def drift_for(self, readme_lines, with_readme=True):
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get("WISH_DEV_RUNTIME_ROOT"))
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "SKILL.md").write_text('---\nname: wish-dev\ndescription: y\n'
                                       'metadata:\n  version: "1.2.3"\n---\n',
                                       encoding="utf-8", newline="\n")
        (root / "CHANGELOG.md").write_text("# 变更\n\n## 1.2.3\n",
                                           encoding="utf-8", newline="\n")
        if with_readme:
            (root / "README.md").write_text("\n".join(readme_lines) + "\n",
                                            encoding="utf-8", newline="\n")
        original = skill.ROOT
        skill.ROOT = root
        self.addCleanup(setattr, skill, "ROOT", original)
        return skill.version_drift()

    def test_matching_current_version_has_no_drift(self):
        self.assertEqual(self.drift_for(["- 当前版本：**1.2.3**"]), [])

    def test_single_quoted_version_is_not_reported_missing(self):
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get("WISH_DEV_RUNTIME_ROOT"))
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "SKILL.md").write_text("---\nname: wish-dev\ndescription: y\n"
                                        "metadata:\n  version: '1.2.3'\n---\n",
                                        encoding="utf-8", newline="\n")
        (root / "CHANGELOG.md").write_text("# 变更\n\n## 1.2.3\n",
                                           encoding="utf-8", newline="\n")
        (root / "README.md").write_text("- 当前版本：**1.2.3**\n",
                                        encoding="utf-8", newline="\n")
        original = skill.ROOT
        skill.ROOT = root
        self.addCleanup(setattr, skill, "ROOT", original)
        self.assertEqual(skill.version_drift(), [])

    def test_another_mapping_version_before_metadata_is_not_drift(self):
        self.drift_for(["当前版本 1.2.3"])
        path = skill.ROOT / "SKILL.md"
        body = path.read_text(encoding="utf-8").replace(
            "metadata:", 'other:\n  version: "9.9.9"\nmetadata:')
        path.write_text(body, encoding="utf-8", newline="\n")
        self.assertEqual(skill.validate([path])["version"], "1.2.3")
        self.assertEqual(skill.version_drift(), [])

    def test_a_second_stale_current_version_is_drift(self):
        issues = self.drift_for(["- 当前版本：**1.2.3**",
                                 "| 正式版 | 当前正式版为 **1.1.0** |"])
        self.assertTrue(any("1.1.0" in issue for issue in issues), issues)

    def test_a_readme_without_a_current_version_is_reported(self):
        self.assertTrue(any("未写出" in issue
                            for issue in self.drift_for(["# 项目"])))

    def test_missing_readme_is_reported(self):
        issues = self.drift_for([], with_readme=False)
        self.assertTrue(any("README.md 缺失" in issue for issue in issues), issues)

    def test_latest_release_wording_is_checked(self):
        issues = self.drift_for(["- 最新正式版：[1.1.0](https://example.invalid/tag)"])
        self.assertTrue(any("1.1.0" in issue for issue in issues), issues)

    def test_historical_versions_on_the_same_line_are_not_drift(self):
        self.assertEqual(self.drift_for(
            ["- 最新正式版：[1.2.3](https://example.invalid/tag)，上一版 1.1.0"]), [])


class ContractAnchorGateTest(unittest.TestCase):
    """A missing P0 contract anchor must fail the gate, not only report WEAK."""

    HEAD = TextResourceValidationTest.HEAD

    def test_a_missing_anchor_fails_validation(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get("WISH_DEV_RUNTIME_ROOT")) as tmp:
            root = Path(tmp)
            (root / "SKILL.md").write_text(self.HEAD, encoding="utf-8", newline="\n")
            original = skill.ROOT
            skill.ROOT = root
            stderr = io.StringIO()
            try:
                with mock.patch.object(skill, "contract_gaps",
                                       return_value=["SKILL.md 缺少锚点「^## 交工标准」"]), \
                     mock.patch.object(sys, "argv", ["package_skill.py", "--check"]), \
                     contextlib.redirect_stderr(stderr):
                    status = skill.main()
            finally:
                skill.ROOT = original
        self.assertEqual(status, 1, "a missing anchor must fail the gate")
        self.assertIn("契约锚点", stderr.getvalue())


class BlockedDirectoryCaseTest(unittest.TestCase):
    def test_a_blocked_directory_is_matched_case_insensitively(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get("WISH_DEV_RUNTIME_ROOT")) as tmp:
            root = Path(tmp)
            (root / "SKILL.md").write_text(TextResourceValidationTest.HEAD,
                                           encoding="utf-8", newline="\n")
            vendored = root / "references" / "NODE_MODULES"
            vendored.mkdir(parents=True)
            (vendored / "bundled.md").write_text("# v\n", encoding="utf-8", newline="\n")
            (root / "references" / "kept.md").write_text("# k\n", encoding="utf-8", newline="\n")
            original = skill.ROOT
            skill.ROOT = root
            try:
                names = [path.relative_to(root).as_posix() for path in skill.resources()]
            finally:
                skill.ROOT = original
        self.assertEqual(sorted(names), ["SKILL.md", "references/kept.md"])


class ListContainerMaskTest(unittest.TestCase):
    """A list or blockquote marker establishes its item's content column (CommonMark),
    so a continuation indented to that column is prose, not document-level indented
    code. Document-level rules stay: 4+ spaces after a blank line is still code, and
    an indented line never breaks a paragraph."""

    HEAD = ('---\nname: wish-dev\ndescription: 用于测试的前置元数据\n'
            'license: "Proprietary"\ncompatibility: "host"\nmetadata:\n  version: "1.0.0"\n---\n')

    def validate_with(self, files):
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get("WISH_DEV_RUNTIME_ROOT"))
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "SKILL.md").write_text(self.HEAD, encoding="utf-8", newline="\n")
        for name, body in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)
        original = skill.ROOT
        skill.ROOT = root
        self.addCleanup(setattr, skill, "ROOT", original)
        return skill.validate([root / "SKILL.md"] + [root / name for name in files])

    def check(self, body):
        return self.validate_with({"references/notes.md": body.encode("utf-8")})

    def test_list_item_four_space_continuation_reports_missing_link(self):
        with self.assertRaises(ValueError) as caught:
            self.check("- 列表项\n\n    [缺失](missing.md)\n")
        message = str(caught.exception)
        self.assertIn("Missing packaged reference", message)
        self.assertIn("original link target: missing.md", message)

    def test_list_item_four_space_continuation_reports_skill_escape(self):
        with self.assertRaises(ValueError) as caught:
            self.check("- 列表项\n\n    [外部](../../outside.md)\n")
        message = str(caught.exception)
        self.assertIn("Reference leaves skill", message)
        self.assertIn("original link target: ../../outside.md", message)

    def test_nested_list_continuation_reports_missing_link(self):
        with self.assertRaises(ValueError) as caught:
            self.check("- 外层\n  - 内层\n\n      [缺失](missing.md)\n")
        message = str(caught.exception)
        self.assertIn("Missing packaged reference", message)
        self.assertIn("original link target: missing.md", message)

    def test_ordered_list_continuation_reports_missing_link(self):
        with self.assertRaises(ValueError) as caught:
            self.check("1. 步骤说明\n\n    [缺失](missing.md)\n")
        message = str(caught.exception)
        self.assertIn("Missing packaged reference", message)
        self.assertIn("original link target: missing.md", message)

    def test_two_space_list_continuation_still_prose(self):
        with self.assertRaises(ValueError) as caught:
            self.check("- 列表项\n\n  [缺失](missing.md)\n")
        self.assertIn("Missing packaged reference", str(caught.exception))

    def test_blockquote_marker_four_space_content_is_example(self):
        try:
            result = self.check("> 引用项\n\n>     [示例](missing.md)\n")
        except ValueError as error:
            # 旧实现把引用内的缩进代码当真实链接：必须是可读的断言失败，不是 ERROR。
            self.fail("引用内缩进代码不得要求打包目标：" + str(error))
        self.assertEqual(result["internal_links_checked"], 0)

    def test_list_marker_five_spaces_opens_code_inside_item(self):
        # CommonMark 5.2：标记后 5 个以上空格只占 1 个内容列，其余是项内缩进代码。
        try:
            result = self.check("-      [示例](missing.md)\n")
        except ValueError as error:
            self.fail("项内缩进代码不得要求打包目标：" + str(error))
        self.assertEqual(result["internal_links_checked"], 0)

    def test_tab_indented_code_after_blank_is_example(self):
        result = self.check("段落第一行\n\n\t[示例](missing.md)\n")
        self.assertEqual(result["internal_links_checked"], 0)

    def test_deeply_indented_list_continuation_is_example(self):
        result = self.check("- 列表项\n\n        [示例](missing.md)\n")
        self.assertEqual(result["internal_links_checked"], 0)

    def test_fenced_example_inside_list_item_is_example(self):
        result = self.check("- 示例：\n\n    ```\n    [示例](missing.md)\n    ```\n")
        self.assertEqual(result["internal_links_checked"], 0)

    def test_paragraph_four_space_continuation_still_prose(self):
        with self.assertRaises(ValueError) as caught:
            self.check("段落第一行\n    [缺失](missing.md)\n")
        self.assertIn("Missing packaged reference", str(caught.exception))

    def test_document_indented_code_after_blank_is_example(self):
        result = self.check("段落第一行\n\n    [示例](missing.md)\n")
        self.assertEqual(result["internal_links_checked"], 0)

    def test_quoted_fence_content_is_example(self):
        result = self.check("> ~~~\n> [示例](missing.md)\n> ~~~\n")
        self.assertEqual(result["internal_links_checked"], 0)

    def test_quoted_list_fence_content_is_example(self):
        result = self.check("> - ~~~\n>   [示例](missing.md)\n>   ~~~\n")
        self.assertEqual(result["internal_links_checked"], 0)

    def test_list_marker_four_spaces_is_content_column(self):
        # CommonMark 5.2: exactly 4 spaces after a list marker stay the content column.
        with self.assertRaises(ValueError) as caught:
            self.check("-    [缺失](missing.md)\n")
        message = str(caught.exception)
        self.assertIn("Missing packaged reference", message)
        self.assertIn("original link target: missing.md", message)

    def test_inline_comment_continuation_is_prose(self):
        # A line inside a multi-line comment keeps the paragraph alive (CommonMark 4.6).
        with self.assertRaises(ValueError) as caught:
            self.check("段落第一行 <!-- 开始\n续行 -->\n    [缺失](missing.md)\n")
        message = str(caught.exception)
        self.assertIn("Missing packaged reference", message)
        self.assertIn("original link target: missing.md", message)

    def test_indented_fence_like_in_list_does_not_open_fence(self):
        # 5-space tildes inside a list item are item code, not a fence opener.
        with self.assertRaises(ValueError) as caught:
            self.check("- 复现步骤：\n-     ~~~\n-     npm test\n-     ~~~\n\n[缺失](missing2.md)\n")
        message = str(caught.exception)
        self.assertIn("Missing packaged reference", message)
        self.assertIn("original link target: missing2.md", message)


class LocalAbsolutePathLinkTest(unittest.TestCase):
    """A Windows drive letter or UNC prefix only LOOKS like a URI scheme: it is a local
    absolute path and must fail the same containment check as its percent-encoded twin."""

    HEAD = ('---\nname: wish-dev\ndescription: 用于测试的前置元数据\n'
            'license: "Proprietary"\ncompatibility: "host"\nmetadata:\n  version: "1.0.0"\n---\n')

    def validate_with(self, files):
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get("WISH_DEV_RUNTIME_ROOT"))
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "SKILL.md").write_text(self.HEAD, encoding="utf-8", newline="\n")
        for name, body in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)
        original = skill.ROOT
        skill.ROOT = root
        self.addCleanup(setattr, skill, "ROOT", original)
        return skill.validate([root / "SKILL.md"] + [root / name for name in files])

    def check(self, body):
        return self.validate_with({"references/notes.md": body.encode("utf-8")})

    def test_bare_drive_forward_slash_link_is_rejected(self):
        with self.assertRaises(ValueError) as caught:
            self.check("[x](C:/Windows/win.ini)\n")
        message = str(caught.exception)
        self.assertIn("Reference leaves skill", message)
        self.assertIn("original link target: C:/Windows/win.ini", message)

    def test_bare_drive_backslash_link_is_rejected(self):
        with self.assertRaises(ValueError) as caught:
            self.check(r"[x](C:\Windows\win.ini)" + "\n")
        message = str(caught.exception)
        self.assertIn("Reference leaves skill", message)
        self.assertIn("original link target: C:\\Windows\\win.ini", message)

    def test_unc_forward_slash_link_is_rejected(self):
        with self.assertRaises(ValueError) as caught:
            self.check("[x](//server/share/x.md)\n")
        self.assertIn("Reference leaves skill", str(caught.exception))

    def test_unc_backslash_link_is_rejected(self):
        with self.assertRaises(ValueError) as caught:
            self.check(r"[x](\\server\share\x.md)" + "\n")
        self.assertIn("Reference leaves skill", str(caught.exception))

    def test_percent_encoded_drive_target_rejected_like_bare_form(self):
        with self.assertRaises(ValueError) as caught:
            self.check("[x](%43%3A%5CWindows%5Cwin.ini)\n")
        self.assertIn("Reference leaves skill", str(caught.exception))

    def test_drive_relative_link_is_rejected(self):
        # C:Windows 是盘符相对路径（冒号后无斜杠），不得被当作单字母 URI scheme 跳过。
        with self.assertRaises(ValueError) as caught:
            self.check("[x](C:Windows/win.ini)\n")
        message = str(caught.exception)
        self.assertIn("Reference leaves skill", message)
        self.assertIn("original link target: C:Windows/win.ini", message)

    def test_drive_letter_in_fence_stays_example(self):
        result = self.check("```\n[x](C:/Windows/win.ini)\n```\n")
        self.assertEqual(result["internal_links_checked"], 0)

    def test_local_absolute_verdict_ignores_the_filesystem(self):
        # On a POSIX runner these cases used to fail: Path.resolve treated "C:\Windows\..."
        # as an ordinary relative name, so the gate reported "Missing packaged reference"
        # instead of "Reference leaves skill". Absolute syntax must be decided before any
        # filesystem lookup so every runner reaches the same verdict.
        original = Path.resolve

        def resolve_without_host(self, *args, **kwargs):
            name = str(self)
            if any(part in name for part in ("Windows", "server")):
                raise AssertionError("host filesystem lookup for " + name)
            return original(self, *args, **kwargs)

        links = ("[x](C:/Windows/win.ini)\n", "[x](%43%3A%5CWindows%5Cwin.ini)\n",
                 "[x](//server/share/x.md)\n", "[x](C:Windows/win.ini)\n")
        with mock.patch.object(Path, "resolve", resolve_without_host):
            for link in links:
                with self.assertRaises(ValueError) as caught:
                    self.check(link)
                self.assertIn("Reference leaves skill", str(caught.exception))

    def test_external_schemes_are_still_skipped(self):
        body = ("[a](http://example.invalid/x.md)\n\n[b](https://example.invalid/x.md)\n\n"
                "[c](mailto:someone@example.invalid)\n\n[d](ftp://example.invalid/x)\n\n"
                "[e](tel:+123456)\n\n[f](file:///etc/hosts)\n\n[g](urn:isbn:000)\n\n"
                "[h](data:text/plain,hello)\n")
        result = self.check(body)
        self.assertEqual(result["internal_links_checked"], 0)

    def test_anchor_and_fragment_semantics_unchanged(self):
        files = {"references/notes.md": b"[a](#sec)\n\n[b](guide.md#frag)\n",
                 "references/guide.md": b"# Guide\n"}
        result = self.validate_with(files)
        self.assertEqual(result["internal_links_checked"], 1)


class LinesMetricTest(unittest.TestCase):
    """The reported line count must match the manifest's real line count: a trailing
    newline does not add a phantom line."""

    def quality(self, manifest):
        patcher = mock.patch.multiple(skill, contract_gaps=mock.DEFAULT, version_drift=mock.DEFAULT)
        mocked = patcher.start()
        mocked["contract_gaps"].return_value = []
        mocked["version_drift"].return_value = []
        self.addCleanup(patcher.stop)
        return skill.skill_quality(manifest)

    def test_lines_with_trailing_newline_counts_real_lines(self):
        self.assertEqual(self.quality("x\n" * 45)["lines"], 45)

    def test_lines_without_trailing_newline_counts_real_lines(self):
        self.assertEqual(self.quality("x\nx")["lines"], 2)

    def test_real_skill_md_reported_lines_match_splitlines(self):
        manifest = (skill.ROOT / "SKILL.md").read_text(encoding="utf-8")
        quality = self.quality(manifest)
        self.assertEqual(quality["lines"], len(manifest.splitlines()))
        self.assertEqual(quality["dimensions"]["completeness"], "PASS")


class DanglingSymlinkTest(unittest.TestCase):
    """A resource entry that cannot be stat-ed (a dangling symlink is the common case)
    is refused, never silently dropped, mirroring the hidden-file rule in resources()."""

    HEAD = ('---\nname: wish-dev\ndescription: 用于测试的前置元数据\n'
            'license: "Proprietary"\ncompatibility: "host"\nmetadata:\n  version: "1.0.0"\n---\n')

    def make_root(self):
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get("WISH_DEV_RUNTIME_ROOT"))
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "SKILL.md").write_text(self.HEAD, encoding="utf-8", newline="\n")
        (root / "references").mkdir()
        original = skill.ROOT
        skill.ROOT = root
        self.addCleanup(setattr, skill, "ROOT", original)
        return root

    def symlink_or_skip(self, target, link_path):
        try:
            os.symlink(str(target), str(link_path))
        except (OSError, NotImplementedError) as error:
            self.skipTest("创建符号链接需要 Windows 开发者模式或特权，本机不可用：" + str(error))

    def test_dangling_symlink_is_refused_not_dropped(self):
        root = self.make_root()
        self.symlink_or_skip(root / "references" / "missing-target.md",
                             root / "references" / "dangling.md")
        with self.assertRaises(ValueError) as caught:
            skill.resources()
        message = str(caught.exception)
        self.assertIn("Refusing to package dangling or unreadable resource links", message)
        self.assertIn("references/dangling.md", message)

    def test_symlink_to_file_outside_repository_is_refused_by_validate(self):
        root = self.make_root()
        outside = tempfile.TemporaryDirectory(dir=os.environ.get("WISH_DEV_RUNTIME_ROOT"))
        self.addCleanup(outside.cleanup)
        target = Path(outside.name) / "elsewhere.md"
        target.write_text("# elsewhere\n", encoding="utf-8", newline="\n")
        self.symlink_or_skip(target, root / "references" / "link.md")
        files = skill.resources()
        with self.assertRaises(ValueError) as caught:
            skill.validate(files)
        self.assertIn("Resource leaves repository", str(caught.exception))


class RealContractAnchorGateTest(unittest.TestCase):
    """The contract gate must pass end-to-end against the real repository, not only
    through a mocked contract_gaps."""

    def test_real_repository_passes_the_contract_gate(self):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with mock.patch.object(sys, "argv", ["package_skill.py", "--check"]), \
             contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            status = skill.main()
        self.assertEqual(status, 0, stderr.getvalue())
        self.assertEqual(json.loads(stdout.getvalue())["skill_quality"]["contract_gaps"], [])


class PackageOutputRejectTest(unittest.TestCase):
    """package() rejects outputs that would shadow a packaged resource or land
    inside a resource directory."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get("WISH_DEV_RUNTIME_ROOT"))
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.files = skill.resources()

    def reject(self, output):
        with mock.patch.object(skill, "validate",
                               return_value={"name": "wish-dev", "version": "1.0.0"}):
            with self.assertRaises(ValueError) as caught:
                skill.package(self.files, {"name": "wish-dev", "version": "1.0.0"}, output)
        return str(caught.exception)

    def test_output_must_not_be_a_packaged_resource(self):
        skill_md = Path(__file__).resolve().parent.parent / "SKILL.md"
        message = self.reject(skill_md)
        self.assertIn("Output must be a .zip outside skill resources", message)

    def test_output_must_have_a_zip_suffix(self):
        message = self.reject(self.tmp / "archive.dat")
        self.assertIn("Output must be a .zip outside skill resources", message)

    def test_output_must_not_land_inside_resource_dirs(self):
        message = self.reject(skill.ROOT / "references" / "inner-package.zip")
        self.assertIn("Do not write archives inside resource directories", message)


class PackagePublishSafetyTest(unittest.TestCase):
    """Every file in the release triple must be a non-aliasing publish target: links,
    hard links and path aliases may never be overwritten, and a failed self-check must
    leave existing artifacts untouched."""

    HEAD = TextResourceValidationTest.HEAD

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get("WISH_DEV_RUNTIME_ROOT"))
        self.addCleanup(tmp.cleanup)
        # Windows temp roots can use an 8.3 short spelling (RUNNER~1); keep one
        # canonical path spelling for test-held targets even when the caller or
        # temporary directory supplied another alias.
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "root"
        self.root.mkdir()
        (self.root / "SKILL.md").write_text(self.HEAD, encoding="utf-8", newline="\n")
        (self.root / "references").mkdir()
        (self.root / "references" / "guide.md").write_text(
            "# guide\n", encoding="utf-8", newline="\n")
        original = skill.ROOT
        skill.ROOT = self.root
        self.addCleanup(setattr, skill, "ROOT", original)
        self.files = skill.resources()
        self.meta = skill.validate(self.files)

    def out_path(self, case):
        folder = self.base / case
        folder.mkdir()
        return folder / "wish-dev-test.zip"

    @staticmethod
    def canonical(path):
        return Path(path).resolve()

    @classmethod
    def path_key(cls, path):
        return os.path.normcase(os.fspath(cls.canonical(path)))

    @staticmethod
    def alternate_spelling(directory):
        """Return a different path spelling that resolves to the same directory."""
        directory = Path(directory).resolve()
        if os.name == "nt":
            try:
                proc = subprocess.run(
                    ["cmd", "/c", f'for %I in ("{directory}") do @echo %~sI'],
                    capture_output=True, text=True, timeout=15)
            except (OSError, subprocess.SubprocessError):
                proc = None
            short_text = proc.stdout.strip() if proc and proc.returncode == 0 else ""
            if short_text:
                short = Path(short_text)
                if (short.exists() and short.resolve() == directory
                        and os.path.normcase(os.fspath(short))
                        != os.path.normcase(os.fspath(directory))):
                    return short
        anchor = directory.parent / ".spelling-anchor"
        anchor.mkdir(exist_ok=True)
        return anchor / ".." / directory.name

    def hardlink(self, target, link):
        try:
            os.link(target, link)
        except (OSError, NotImplementedError) as error:
            self.skipTest("filesystem cannot create a hard link here: " + str(error))

    def symlink(self, target, link):
        try:
            os.symlink(str(target), str(link))
        except (OSError, NotImplementedError) as error:
            self.skipTest("creating a symbolic link is unavailable here: " + str(error))

    def test_hard_linked_archive_is_refused_without_touching_the_source(self):
        out = self.out_path("hard-archive")
        self.hardlink(self.root / "SKILL.md", out)
        before = (self.root / "SKILL.md").read_bytes()
        with self.assertRaisesRegex(ValueError, "hard-linked|hard link"):
            skill.package(self.files, self.meta, out)
        self.assertEqual((self.root / "SKILL.md").read_bytes(), before)
        self.assertFalse((out.parent / "wish-dev-test.manifest.json").exists())
        self.assertFalse((out.parent / "wish-dev-test.zip.sha256").exists())

    def test_hard_linked_manifest_and_checksum_are_refused(self):
        for leaf in ("wish-dev-test.manifest.json", "wish-dev-test.zip.sha256"):
            with self.subTest(leaf=leaf):
                out = self.out_path("hard-" + leaf.replace(".", "-"))
                self.hardlink(self.root / "references" / "guide.md",
                              out.parent / leaf)
                before = (self.root / "references" / "guide.md").read_bytes()
                with self.assertRaisesRegex(ValueError, "hard-linked|hard link"):
                    skill.package(self.files, self.meta, out)
                self.assertEqual((self.root / "references" / "guide.md").read_bytes(),
                                 before)
                self.assertFalse(out.exists())

    def test_hard_link_to_an_unrelated_file_is_refused(self):
        out = self.out_path("hard-unrelated")
        victim = self.base / "victim.txt"
        victim.write_bytes(b"keep me\n")
        self.hardlink(victim, out.parent / "wish-dev-test.manifest.json")
        with self.assertRaisesRegex(ValueError, "hard-linked|hard link"):
            skill.package(self.files, self.meta, out)
        self.assertEqual(victim.read_bytes(), b"keep me\n")
        self.assertFalse(out.exists())

    def test_symlinked_artifact_targets_are_refused(self):
        for leaf in ("wish-dev-test.zip", "wish-dev-test.manifest.json",
                     "wish-dev-test.zip.sha256"):
            with self.subTest(leaf=leaf):
                out = self.out_path("sym-" + leaf.replace(".", "-"))
                victim = self.base / ("victim-" + leaf.replace(".", "-") + ".txt")
                victim.write_bytes(b"keep me\n")
                self.symlink(victim, out.parent / leaf)
                with self.assertRaisesRegex(ValueError, "symbolic link|junction"):
                    skill.package(self.files, self.meta, out)
                self.assertEqual(victim.read_bytes(), b"keep me\n")

    def mutate_source(self):
        (self.root / "references" / "guide.md").write_text(
            "# guide\n\nchanged content\n", encoding="utf-8", newline="\n")

    def test_existing_regular_triple_is_replaced_with_new_content(self):
        out = self.out_path("replace")
        first = skill.package(self.files, self.meta, out)
        old = {path: path.read_bytes()
               for path in (out, out.parent / first["manifest"],
                            out.parent / first["checksum"])}
        self.mutate_source()
        second = skill.package(self.files, self.meta, out)
        self.assertNotEqual(first["sha256"], second["sha256"])
        for path, old_body in old.items():
            new_body = path.read_bytes()
            self.assertNotEqual(new_body, old_body, path.name)
        self.assertEqual([path for path in out.parent.iterdir()
                          if path.name.endswith(".tmp")], [])

    def test_real_tampering_of_each_artifact_is_rejected_before_publish(self):
        out = self.out_path("tampered")
        first = skill.package(self.files, self.meta, out)
        snapshot = {path: path.read_bytes()
                    for path in (out, out.parent / first["manifest"],
                                 out.parent / first["checksum"])}
        self.mutate_source()
        real_verify = skill._verify_publish_triple

        for kind in ("archive", "manifest", "checksum"):
            with self.subTest(kind=kind):
                def tamper(archive_tmp, manifest_tmp, checksum_tmp,
                           name, version, archive_name, entries):
                    if kind == "archive":
                        with zipfile.ZipFile(archive_tmp, "w",
                                             zipfile.ZIP_DEFLATED) as altered:
                            for member, body in entries:
                                if member.endswith("SKILL.md"):
                                    body = body + b"tampered"
                                altered.writestr(member, body)
                    elif kind == "manifest":
                        data = json.loads(manifest_tmp.read_text(encoding="utf-8"))
                        data["sha256"] = "0" * 64
                        manifest_tmp.write_text(
                            json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8", newline="\n")
                    else:
                        checksum_tmp.write_text(
                            "0" * 64 + "  " + archive_name + "\n",
                            encoding="utf-8", newline="\n")
                    return real_verify(archive_tmp, manifest_tmp, checksum_tmp,
                                       name, version, archive_name, entries)

                pattern = {"archive": "ZIP member differs from source",
                           "manifest": "Manifest self-check failed",
                           "checksum": "Checksum self-check failed"}[kind]
                with mock.patch.object(skill, "_verify_publish_triple",
                                       side_effect=tamper):
                    with self.assertRaisesRegex(ValueError, pattern):
                        skill.package(self.files, self.meta, out)
                for path, body in snapshot.items():
                    self.assertEqual(path.read_bytes(), body, path.name)
                self.assertEqual([path for path in out.parent.iterdir()
                                  if path.name.endswith(".tmp")], [])

    def test_replace_failure_restores_distinguishable_old_bytes(self):
        out = self.out_path("replace-failure")
        first = skill.package(self.files, self.meta, out)
        manifest_path = out.parent / first["manifest"]
        checksum_path = out.parent / first["checksum"]
        snapshot = {path: path.read_bytes()
                    for path in (out, manifest_path, checksum_path)}
        self.mutate_source()
        real_replace = os.replace
        calls = {"count": 0}
        seen = {}

        def flaky_replace(source, destination):
            calls["count"] += 1
            if calls["count"] == 3:
                # The first two targets are already the new bytes here.
                seen["manifest"] = manifest_path.read_bytes()
                seen["checksum"] = checksum_path.read_bytes()
                seen["archive_new"] = Path(source).read_bytes()
                raise OSError("simulated replace failure")
            return real_replace(source, destination)

        with mock.patch.object(os, "replace", side_effect=flaky_replace):
            with self.assertRaisesRegex(OSError, "simulated replace failure"):
                skill.package(self.files, self.meta, out)
        self.assertGreaterEqual(calls["count"], 3)
        self.assertNotEqual(seen["manifest"], snapshot[manifest_path])
        self.assertNotEqual(seen["checksum"], snapshot[checksum_path])
        self.assertNotEqual(seen["archive_new"], snapshot[out])
        for path, body in snapshot.items():
            self.assertEqual(path.read_bytes(), body, path.name)
        self.assertEqual([path for path in out.parent.iterdir()
                          if path.name.endswith(".tmp")], [])

    def test_rollback_failure_aggregates_errors_and_preserves_backup(self):
        out = self.out_path("rollback-failure")
        first = skill.package(self.files, self.meta, out)
        manifest_path = out.parent / first["manifest"]
        checksum_path = out.parent / first["checksum"]
        snapshot = {path: path.read_bytes()
                    for path in (out, manifest_path, checksum_path)}
        self.mutate_source()
        real_replace = os.replace
        calls = {"count": 0}

        def flaky_replace(source, destination):
            calls["count"] += 1
            if calls["count"] == 3:
                raise OSError("simulated publish failure")
            if calls["count"] == 4:
                raise OSError("simulated restore failure")
            return real_replace(source, destination)

        with mock.patch.object(os, "replace", side_effect=flaky_replace):
            with self.assertRaises(OSError) as caught:
                skill.package(self.files, self.meta, out)
        message = str(caught.exception)
        self.assertIn("simulated publish failure", message)
        self.assertIn("simulated restore failure", message)
        backups = [path for path in out.parent.iterdir()
                   if path.name.startswith(".wish-dev-test.zip.sha256.")
                   and path.name.endswith(".tmp")]
        self.assertEqual(len(backups), 1, backups)
        self.assertIn(str(self.canonical(backups[0])), message)
        self.assertEqual(backups[0].read_bytes(), snapshot[checksum_path])
        self.assertEqual(manifest_path.read_bytes(), snapshot[manifest_path])
        self.assertEqual(out.read_bytes(), snapshot[out])
        self.assertNotEqual(checksum_path.read_bytes(), snapshot[checksum_path])

    def test_rollback_delete_failure_is_not_swallowed(self):
        out = self.out_path("rollback-delete-failure")
        checksum_path = out.parent / "wish-dev-test.zip.sha256"
        alias_dir = self.alternate_spelling(out.parent)
        write_out = alias_dir / out.name
        alias_checksum = alias_dir / "wish-dev-test.zip.sha256"
        self.assertNotEqual(os.fspath(write_out.parent), os.fspath(out.parent))
        self.assertNotEqual(os.fspath(alias_checksum), os.fspath(checksum_path))
        real_replace = os.replace
        real_unlink = Path.unlink
        calls = {"count": 0}
        fired = {"delete": 0}

        def flaky_replace(source, destination):
            calls["count"] += 1
            if calls["count"] == 3:
                raise OSError("simulated publish failure")
            return real_replace(source, destination)

        def flaky_unlink(path):
            if path.exists() and self.path_key(path) == self.path_key(alias_checksum):
                fired["delete"] += 1
                raise OSError("simulated rollback delete failure")
            return real_unlink(path)

        with mock.patch.object(os, "replace", side_effect=flaky_replace), \
                mock.patch.object(Path, "unlink", flaky_unlink):
            with self.assertRaises(OSError) as caught:
                skill.package(self.files, self.meta, write_out)
        self.assertEqual(fired["delete"], 1)
        message = str(caught.exception)
        self.assertIn("simulated publish failure", message)
        self.assertIn("simulated rollback delete failure", message)
        self.assertIn(str(self.canonical(checksum_path)), message)
        # The failed delete leaves the new checksum target in place; the other new
        # targets were rolled back and no backup existed to retain.
        self.assertTrue(checksum_path.exists())
        self.assertFalse((out.parent / "wish-dev-test.manifest.json").exists())
        self.assertFalse(out.exists())
        self.assertEqual([path for path in out.parent.iterdir()
                          if path.name.endswith(".tmp")], [])

    def test_backup_cleanup_failure_after_publish_is_reported_separately(self):
        out = self.out_path("cleanup-failure")
        write_out = self.alternate_spelling(out.parent) / out.name
        self.assertNotEqual(os.fspath(write_out.parent), os.fspath(out.parent))
        first = skill.package(self.files, self.meta, out)
        manifest_path = out.parent / first["manifest"]
        checksum_path = out.parent / first["checksum"]
        old = {out: out.read_bytes(), manifest_path: manifest_path.read_bytes(),
               checksum_path: checksum_path.read_bytes()}
        self.mutate_source()
        real_unlink = Path.unlink
        fired = {"cleanup": 0}

        def flaky_unlink(path):
            if path.name.startswith(".") and path.name.endswith(".tmp") and path.exists():
                fired["cleanup"] += 1
                raise OSError("simulated backup cleanup failure")
            return real_unlink(path)

        with mock.patch.object(Path, "unlink", flaky_unlink):
            with self.assertRaises(OSError) as caught:
                skill.package(self.files, self.meta, write_out)
        self.assertEqual(fired["cleanup"], 3)
        message = str(caught.exception)
        self.assertIn("Published release artifacts", message)
        self.assertIn("backup cleanup failed", message)
        self.assertIn("simulated backup cleanup failure", message)
        for path, old_body in old.items():
            self.assertNotEqual(path.read_bytes(), old_body, path.name)
        backups = [path for path in out.parent.iterdir()
                   if path.name.startswith(".") and path.name.endswith(".tmp")]
        self.assertEqual(len(backups), 3, backups)
        for backup in backups:
            self.assertIn(str(self.canonical(backup)), message)
            origin = max((path for path in old
                          if backup.name.startswith("." + path.name + ".")),
                         key=lambda path: len(path.name))
            self.assertEqual(backup.read_bytes(), old[origin])


class DirLinkRejectTest(unittest.TestCase):
    """A valid symlink or Windows junction that IS a resource directory is refused,
    never followed. Real directories and file links keep their current policy; a
    directory link is a hard error even when its name looks like an explicitly-skipped
    cache dir (the link is refused, only a REAL cache dir is skipped)."""

    HEAD = TextResourceValidationTest.HEAD

    def make_root(self):
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get("WISH_DEV_RUNTIME_ROOT"))
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "SKILL.md").write_text(self.HEAD, encoding="utf-8", newline="\n")
        original = skill.ROOT
        skill.ROOT = root
        self.addCleanup(setattr, skill, "ROOT", original)
        return root

    def dir_link(self, target, link):
        """Create a directory link: a Windows junction (no elevation) or a POSIX
        symlink. Skip only if neither primitive is available."""
        if os.name == "nt":
            proc = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                                  capture_output=True, text=True)
            if proc.returncode != 0:
                self.skipTest("mklink /J unavailable: " + (proc.stderr or proc.stdout).strip())
        else:
            try:
                os.symlink(str(target), str(link))
            except OSError as error:
                self.skipTest("directory symlink unavailable: " + str(error))

    def test_internal_directory_link_is_refused(self):
        root = self.make_root()
        real = root / "refs_real"
        real.mkdir()
        (real / "guide.md").write_text("# g\n", encoding="utf-8", newline="\n")
        (root / "references").mkdir()
        (root / "references" / "kept.md").write_text("# k\n", encoding="utf-8", newline="\n")
        self.dir_link(real, root / "references" / "linked")
        with self.assertRaises(ValueError) as caught:
            skill.resources()
        message = str(caught.exception)
        self.assertIn("references/linked", message)
        self.assertIn("directory link", message.lower())

    def test_top_level_resource_dir_link_is_refused(self):
        root = self.make_root()
        real = root / "refs_real"
        real.mkdir()
        (real / "guide.md").write_text("# g\n", encoding="utf-8", newline="\n")
        self.dir_link(real, root / "references")
        with self.assertRaises(ValueError) as caught:
            skill.resources()
        self.assertIn("references", str(caught.exception))

    def test_real_directory_and_files_are_still_packaged(self):
        root = self.make_root()
        (root / "references").mkdir()
        (root / "references" / "nested").mkdir()
        (root / "references" / "nested" / "deep.md").write_text("# d\n",
                                                                 encoding="utf-8", newline="\n")
        names = [path.relative_to(root).as_posix() for path in skill.resources()]
        self.assertIn("references/nested/deep.md", names)

    def test_cache_named_dir_link_is_refused_not_skipped(self):
        root = self.make_root()
        real = root / "cache_src"
        real.mkdir()
        (real / "x.md").write_text("# x\n", encoding="utf-8", newline="\n")
        (root / "references").mkdir()
        self.dir_link(real, root / "references" / "__pycache__")
        with self.assertRaises(ValueError) as caught:
            skill.resources()
        self.assertIn("__pycache__", str(caught.exception))


class DirLinkClosureTest(unittest.TestCase):
    """Closure: the explicit traversal refuses directory links before descending,
    catches dangling links and top-level dangling junctions that is_dir() would
    silently skip, confirms a cache dir is real before pruning, and keeps the
    ordinary file-link policy."""

    HEAD = TextResourceValidationTest.HEAD

    def make_root(self):
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get("WISH_DEV_RUNTIME_ROOT"))
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "SKILL.md").write_text(self.HEAD, encoding="utf-8", newline="\n")
        original = skill.ROOT
        skill.ROOT = root
        self.addCleanup(setattr, skill, "ROOT", original)
        return root

    def junction(self, target, link):
        if os.name == "nt":
            proc = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                                  capture_output=True, text=True)
            if proc.returncode != 0:
                self.skipTest("mklink /J unavailable: " + (proc.stderr or proc.stdout).strip())
        else:
            try:
                os.symlink(str(target), str(link))
            except OSError as error:
                self.skipTest("directory symlink unavailable: " + str(error))

    def file_symlink(self, target, link):
        try:
            os.symlink(str(target), str(link))
        except OSError as error:
            self.skipTest("file symlink unavailable: " + str(error))

    def names(self):
        return [p.relative_to(skill.ROOT).as_posix() for p in skill.resources()]

    def test_top_level_dangling_dir_link_refused(self):
        root = self.make_root()
        # A junction to a path that does not exist: a DANGLING junction. is_dir() is
        # False, so the old is_dir() guard silently skipped it; it must be refused.
        self.junction(root / "gone_real", root / "references")
        with self.assertRaises(ValueError) as caught:
            skill.resources()
        self.assertIn("references", str(caught.exception))

    def test_internal_dangling_dir_link_refused(self):
        root = self.make_root()
        (root / "references").mkdir()
        (root / "references" / "kept.md").write_text("# k\n", encoding="utf-8", newline="\n")
        target = root / "gone"
        target.mkdir()
        self.junction(target, root / "references" / "linked")
        target.rmdir()
        with self.assertRaises(ValueError) as caught:
            skill.resources()
        self.assertIn("references/linked", str(caught.exception))

    def test_existing_ordinary_file_link_still_packaged(self):
        root = self.make_root()
        (root / "references").mkdir()
        (root / "references" / "real.md").write_text("# real\n", encoding="utf-8", newline="\n")
        self.file_symlink(root / "references" / "real.md", root / "references" / "linked.md")
        got = self.names()
        self.assertIn("references/linked.md", got)
        self.assertIn("references/real.md", got)

    def test_real_cache_dir_pruned(self):
        root = self.make_root()
        (root / "references").mkdir()
        (root / "references" / "__pycache__").mkdir()
        (root / "references" / "__pycache__" / "x.md").write_text("# x\n", encoding="utf-8", newline="\n")
        (root / "references" / "kept.md").write_text("# k\n", encoding="utf-8", newline="\n")
        got = self.names()
        self.assertIn("references/kept.md", got)
        self.assertNotIn("references/__pycache__/x.md", got)


class ZipDeterminismTest(unittest.TestCase):
    """Under one compressor, identical names+content must give one digest even when the
    source mtime changes: the archive's date/mode/OS bytes are normalized, while readback,
    the manifest and the .sha256 are kept."""

    HEAD = TextResourceValidationTest.HEAD

    def build(self, base):
        root = Path(base)
        root.mkdir()
        (root / "SKILL.md").write_text(self.HEAD, encoding="utf-8", newline="\n")
        (root / "references").mkdir()
        (root / "references" / "guide.md").write_text("# guide\n", encoding="utf-8", newline="\n")
        return root

    def package_root(self, root, out):
        original = skill.ROOT
        skill.ROOT = root
        try:
            files = skill.resources()
            meta = skill.validate(files)
            return files, skill.package(files, meta, out)
        finally:
            skill.ROOT = original

    def test_digest_is_independent_of_source_mtime(self):
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get("WISH_DEV_RUNTIME_ROOT"))
        self.addCleanup(tmp.cleanup)
        root = self.build(Path(tmp.name) / "root")
        out1 = Path(tmp.name) / "first.zip"
        files, first = self.package_root(root, out1)
        for path in files:
            os.utime(path, (1600000000, 1600000000))
        out2 = Path(tmp.name) / "second.zip"
        _, second = self.package_root(root, out2)
        self.assertEqual(first["sha256"], second["sha256"],
                         "digest must not depend on source mtime")

    def test_entries_are_metadata_normalized(self):
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get("WISH_DEV_RUNTIME_ROOT"))
        self.addCleanup(tmp.cleanup)
        root = self.build(Path(tmp.name) / "root")
        out1 = Path(tmp.name) / "first.zip"
        files, _ = self.package_root(root, out1)
        for path in files:
            os.utime(path, (1700000000, 1700000000))
        out2 = Path(tmp.name) / "second.zip"
        _, _ = self.package_root(root, out2)
        with zipfile.ZipFile(out1) as one, zipfile.ZipFile(out2) as two:
            for index, info in enumerate(one.infolist()):
                self.assertEqual(info.create_system, 3,
                                 "OS byte must be normalized, not the build host")
                self.assertEqual(info.compress_type, zipfile.ZIP_DEFLATED)
                self.assertEqual(info.date_time, two.infolist()[index].date_time,
                                 "entry date must not follow the source mtime")


class MarkdownCaseSensitivityTest(unittest.TestCase):
    """A markdown reference matches the real ZIP member name EXACTLY, by case, after
    lexical (POSIX) normalization. No lowercasing, no host case-folding."""

    HEAD = TextResourceValidationTest.HEAD

    def validate_with(self, files):
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get("WISH_DEV_RUNTIME_ROOT"))
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "SKILL.md").write_text(self.HEAD, encoding="utf-8", newline="\n")
        for name, body in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)
        original = skill.ROOT
        skill.ROOT = root
        self.addCleanup(setattr, skill, "ROOT", original)
        return skill.validate([root / "SKILL.md"] + [root / name for name in files])

    def test_exact_case_reference_is_counted(self):
        result = self.validate_with({"references/notes.md": b"[x](Guide.md)\n",
                                     "references/Guide.md": b"# g\n"})
        self.assertEqual(result["internal_links_checked"], 1)

    def test_wrong_case_reference_is_missing(self):
        with self.assertRaisesRegex(ValueError, "Missing packaged reference"):
            self.validate_with({"references/notes.md": b"[x](guide.md)\n",
                                "references/Guide.md": b"# g\n"})

    def test_case_aliases_normalize_to_the_exact_member(self):
        result = self.validate_with({
            "references/notes.md": b"[a](./Guide.md)\n\n[b](../assets/Logo.png)\n"
                                   b"[c](Guide.md)\n",
            "references/Guide.md": b"# g\n",
            "assets/Logo.png": b"png\n"})
        self.assertEqual(result["internal_links_checked"], 3)

    def test_wrong_case_alias_is_missing(self):
        with self.assertRaisesRegex(ValueError, "Missing packaged reference"):
            self.validate_with({"references/notes.md": b"[a](./guide.md)\n",
                                "references/Guide.md": b"# g\n"})

    def test_wrong_case_in_code_stay_example(self):
        fence = chr(96) * 3
        body = fence + "\n[x](guide.md)\n" + fence + "\n"
        result = self.validate_with({"references/notes.md": body.encode("utf-8"),
                                     "references/Guide.md": b"# g\n"})
        self.assertEqual(result["internal_links_checked"], 0)
class EmptyDirPackageTest(unittest.TestCase):
    """An empty resource directory is skipped by the walk, not produced as a ZIP entry."""

    HEAD = TextResourceValidationTest.HEAD

    def test_empty_directories_never_become_entries(self):
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get("WISH_DEV_RUNTIME_ROOT"))
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        original = skill.ROOT
        try:
            for name in ("references", "assets", "scripts"):
                if not (root / name).is_dir():
                    (root / name).mkdir()
            (root / "references" / "empty").mkdir()
            (root / "SKILL.md").write_text(self.HEAD, encoding="utf-8", newline="\n")
            skill.ROOT = root
            out = Path(tmp.name) / "empty.zip"
            files = skill.resources()
            meta = skill.validate(files)
            result = skill.package(files, meta, out)
            names = [Path(p).name for p in files]
            for name in ("empty", "empty.zip", "empty/"):
                self.assertNotIn(name, names)
        finally:
            skill.ROOT = original

    def test_package_manifests_no_directory_entries_for_empty_dirs(self):
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get("WISH_DEV_RUNTIME_ROOT"))
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        original = skill.ROOT
        try:
            for name in ("references", "assets", "scripts"):
                if not (root / name).is_dir():
                    (root / name).mkdir()
            (root / "assets" / "void").mkdir()
            (root / "SKILL.md").write_text(self.HEAD, encoding="utf-8", newline="\n")
            skill.ROOT = root
            out = Path(tmp.name) / "void.zip"
            files = skill.resources()
            meta = skill.validate(files)
            result = skill.package(files, meta, out)
            manifest = json.loads((out.parent / result["manifest"]).read_text(encoding="utf-8"))
            self.assertFalse(any(name.endswith("/") for name in manifest["files"]),
                             manifest["files"])
            with zipfile.ZipFile(out) as archive:
                self.assertFalse(any(info.is_dir() for info in archive.infolist()),
                                 "an empty directory must not be emitted as a ZIP entry")
        finally:
            skill.ROOT = original

    def test_empty_dir_alongside_real_files_is_ignored_and_files_still_packaged(self):
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get("WISH_DEV_RUNTIME_ROOT"))
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        original = skill.ROOT
        try:
            (root / "references").mkdir(exist_ok=True)
            (root / "references" / "empty").mkdir()
            (root / "references" / "kept.md").write_text("# kept\n", encoding="utf-8",
                                                          newline="\n")
            (root / "SKILL.md").write_text(self.HEAD, encoding="utf-8", newline="\n")
            skill.ROOT = root
            names = [p.relative_to(root).as_posix() for p in skill.resources()]
            self.assertNotIn("references/empty", names)
            self.assertIn("references/kept.md", names)
        finally:
            skill.ROOT = original


class LongPathPackageTest(unittest.TestCase):
    """A relative path longer than 260 characters (the Windows MAX_PATH scenario) must
    stay intact through resources(), validate() and package(): packaged entries keep
    their full names and byte content, never a silent drop. Skipped on hosts that
    refuse to create the file at all."""

    HEAD = TextResourceValidationTest.HEAD

    def test_long_relative_path_is_packaged_intact(self):
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get("WISH_DEV_RUNTIME_ROOT"))
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        original = skill.ROOT
        try:
            depth = "a" * 125 + "/"
            rel = "references/" + depth * 2 + "note.md"
            self.assertGreater(len(rel), 260)
            target = root / rel
            try:
                target.parent.mkdir(parents=True)
            except OSError:
                self.skipTest("host cannot create a >260-char path")
            body = "# deep note\n"
            target.write_text(body, encoding="utf-8", newline="\n")
            (root / "SKILL.md").write_text(self.HEAD, encoding="utf-8", newline="\n")
            skill.ROOT = root
            names = [p.relative_to(root).as_posix() for p in skill.resources()]
            self.assertIn(rel, names, "the long path must be collected, not dropped")
            out = Path(tmp.name) / "long.zip"
            meta = skill.validate(skill.resources())
            result = skill.package(skill.resources(), meta, out)
            manifest = json.loads((out.parent / result["manifest"]).read_text(encoding="utf-8"))
            member = "wish-dev/" + rel
            self.assertIn(member, manifest["files"])
            with zipfile.ZipFile(out) as archive:
                self.assertEqual(archive.read(member), body.encode("utf-8"))
        finally:
            skill.ROOT = original

    def test_host_that_refuses_to_create_a_long_path_does_not_crash(self):
        # Hosts that enforce MAX_PATH cannot even create the fixture; the walk must
        # stay quiet, not raise on an entry that never existed on disk.
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get("WISH_DEV_RUNTIME_ROOT"))
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        original = skill.ROOT
        try:
            long_rel = "references/" + ("a" * 200 + "/") * 2 + "note.md"
            target = root / long_rel
            try:
                target.parent.mkdir(parents=True)
                target.write_text("x\n", encoding="utf-8", newline="\n")
                created = True
            except OSError:
                created = False
            skill.ROOT = root
            if not created:
                # No crash on a host that refused the path: resources() only sees what
                # exists, so the long name simply is not among the entries.
                names = [p.relative_to(root).as_posix() for p in skill.resources()]
                self.assertNotIn(long_rel, names)
        finally:
            skill.ROOT = original

    def test_zip_member_name_keeps_full_length(self):
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get("WISH_DEV_RUNTIME_ROOT"))
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        original = skill.ROOT
        try:
            long_rel = "assets/" + ("b" * 150 + "/") * 2 + "icon.png"
            target = root / long_rel
            try:
                target.parent.mkdir(parents=True)
            except OSError:
                self.skipTest("host cannot create a long path")
            target.write_bytes(b"\x89PNG fixture bytes\n")
            (root / "SKILL.md").write_text(self.HEAD, encoding="utf-8", newline="\n")
            skill.ROOT = root
            out = Path(tmp.name) / "long2.zip"
            files = skill.resources()
            meta = skill.validate(files)
            skill.package(files, meta, out)
            with zipfile.ZipFile(out) as archive:
                self.assertIn("wish-dev/" + long_rel, archive.namelist())
                self.assertEqual(archive.read("wish-dev/" + long_rel),
                                 b"\x89PNG fixture bytes\n")
        finally:
            skill.ROOT = original


class BomToleranceTest(unittest.TestCase):
    """A UTF-8 BOM is tolerated where the content is never parsed (.md link checks and
    .json pass through) but a .py BOM reaches ast.parse() and must fail validation
    with a SyntaxError."""

    HEAD = TextResourceValidationTest.HEAD

    def with_root(self, files):
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get("WISH_DEV_RUNTIME_ROOT"))
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "SKILL.md").write_text(self.HEAD, encoding="utf-8", newline="\n")
        for name, body in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)
        original = skill.ROOT
        skill.ROOT = root
        self.addCleanup(setattr, skill, "ROOT", original)
        return root

    BOM = b"\xef\xbb\xbf"

    def test_bom_markdown_and_json_are_not_rejected(self):
        root = self.with_root({
            "references/bom.md": self.BOM + b"[x](guide.md)\n",
            "references/guide.md": b"# g\n",
            "references/bom.json": self.BOM + b"{\n  \"k\": 1\n}\n",
        })
        result = skill.validate([root / "SKILL.md"]
                               + [root / "references" / "bom.md",
                                  root / "references" / "guide.md",
                                  root / "references" / "bom.json"])
        self.assertEqual(result["internal_links_checked"], 1,
                         "a BOM must not break the .md link scan")

    def test_bom_python_fails_validation(self):
        root = self.with_root({
            "scripts/bom.py": self.BOM + b"def f():\n    return 1\n",
        })
        with self.assertRaises((ValueError, SyntaxError)) as caught:
            skill.validate([root / "SKILL.md", root / "scripts" / "bom.py"])
        self.assertIsInstance(caught.exception, (ValueError, SyntaxError))
        message = str(caught.exception)
        self.assertTrue("bom.py" in message, message)


if __name__ == "__main__":
    unittest.main()
