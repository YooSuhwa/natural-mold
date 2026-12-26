import unittest

from scan import language_for, scan_file


class CommentScanTest(unittest.TestCase):
    def test_python_prose_and_executable_metadata(self):
        source = (
            b"#!/usr/bin/python\r\n# coding: utf-8\r\n# /// script\r\n"
            b'# dependencies = ["requests"]\r\n# ///\r\n'
            b'"""# a docstring"""\r\nx = f"# {1}"  # prose\r\n'
            b"# standalone\r\nx()  # noqa: F821\r\n"
        )
        rows = scan_file("cli.py", source)
        self.assertEqual(
            [r["protected"] for r in rows],
            [
                "interpreter",
                "encoding",
                *(["script metadata"] * 3),
                "",
                "",
                "tool directive",
            ],
        )
        self.assertEqual([r["whole_lines"] for r in rows if not r["protected"]], [[], [8]])
        for r in rows:
            self.assertEqual(source[r["start_byte"] : r["end_byte"]].decode(), r["text"])

    def test_tsx_tokens_and_physical_lines(self):
        source = (
            "const 가 = 'https://host'; // 한국어\n"
            "const expr = /a\\/\\/b/;\n"
            "const t = `/* raw */ ${1 /* expression */}`;\n"
            "const e = <div>// text\n"
            "  {/* a\n"
            "  b */}\n"
            "</div>;\n"
            "/* first */ /* second */\n"
            "x /* from\n"
            "  to */ + y;\n"
        ).encode()
        rows = scan_file("test.tsx", source)
        self.assertEqual([r["start"] for r in rows], [1, 3, 5, 8, 8, 9])
        self.assertEqual([n for r in rows for n in r["whole_lines"]], [5, 6, 8])

    def test_html_mixed_languages_and_script_payloads(self):
        rows = scan_file(
            "index.html",
            b'<!-- title -->\n<script type="module">\n'
            b'const x = "// text"; // js\n</script>\n<style>\n/* css */\n</style>\n'
            b'<script type="application/json">"// data"</script>\n',
        )
        self.assertEqual([r["text"] for r in rows], ["<!-- title -->", "// js", "/* css */"])
        self.assertEqual([r["whole_lines"] for r in rows], [[1], [], [6]])

    def test_layer_specific_literal_syntax(self):
        examples = [
            ("ci.yml", b'run: |\n  echo "# text"\n# yaml\n', ["# yaml"]),
            ("conf.toml", b'x="""\n# payload\n"""\n# toml\n', ["# toml"]),
            (
                "q.sql",
                b"select '-- text', $$-- more$$; /* block */ -- line",
                ["/* block */", "-- line"],
            ),
            (
                "script.sh",
                b"cat <<'EOF'\n# text\nEOF\necho '# x' # shell\n",
                ["# shell"],
            ),
            (
                "alias/.env.example",
                b'X="a\n# literal" # tail\n# config\n',
                ["# tail", "# config"],
            ),
            (
                "backend/app/authz/model.fga",
                b"define a: [org#member] // note\n",
                ["// note"],
            ),
            (
                "Dockerfile",
                b"FROM alpine\nRUN cat <<EOF\n# payload\nEOF\n# docker\n",
                ["# docker"],
            ),
        ]
        for path, source, expected in examples:
            with self.subTest(path=path):
                self.assertEqual([r["text"] for r in scan_file(path, source)], expected)

    def test_machine_consumed_comments(self):
        examples = [
            ("a.ts", b'/// <reference types="node" />'),
            ("a.ts", b"// @vitest-environment node"),
            ("a.ts", b"// eslint-disable-next-line no-console"),
            ("a.ts", b"// @ts-expect-error exercise a runtime contract"),
            ("a.mjs", b"/** @param {string} value */"),
            ("theme.css", b"/* @license MIT */"),
            ("Dockerfile", b"# syntax=docker/dockerfile:1"),
            ("app.py", b"x() # prerequisite  # noqa: F821"),
            ("backend/app/seed/system_skill_packages/x/script.py", b"# content-hashed"),
        ]
        for path, source in examples:
            with self.subTest(path=path, source=source):
                (row,) = scan_file(path, source)
                self.assertTrue(row["protected"])
                self.assertEqual(row["whole_lines"], [])

    def test_eslint_globals_require_a_block_directive(self):
        source = (
            b"// global chat navigator (in the root layout shell), which is outside the chat\n"
            b"// globals widget:readonly\n"
            b"/** global options for this component */\n"
            b"/*global widget */\n"
            b"/*\n globals widget:readonly, host:writable */\n"
        )
        rows = scan_file("layout.tsx", source)
        self.assertEqual(
            [row["protected"] for row in rows],
            ["", "", "", "tool directive", "tool directive"],
        )
        self.assertEqual([line for row in rows for line in row["whole_lines"]], [1, 2, 3])

    def test_selected_scope_and_exclusions(self):
        self.assertEqual(language_for(".husky/pre-commit"), "bash")
        self.assertEqual(language_for("backend/app/skills/intake/agent_record.py"), "python")
        self.assertEqual(language_for("backend/vendor/skillevaluator-1.5.0/own.py"), "python")
        self.assertEqual(language_for("office/tsconfig.json"), "json")
        for path in [
            "vendor/upstream.ts",
            "backend/vendor/skillevaluator-1.5.0/skillevaluator/evidence.py",
            "frontend/src/components/agent-prism/trace.ts",
            "bun.lock",
            "frontend/e2e/fixtures/safe-content-frame/shim.html",
            "docs/design-docs/adr.md",
            "db.json",
        ]:
            self.assertIsNone(language_for(path))


if __name__ == "__main__":
    unittest.main()
