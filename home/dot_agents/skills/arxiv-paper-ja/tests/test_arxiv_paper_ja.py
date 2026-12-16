"""Unit tests for arxiv-paper-ja scripts and skill contract (stdlib only)."""

from __future__ import annotations

import contextlib
import gzip
import importlib.util
import io
import json
import re
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SKILL_DIR = Path(__file__).resolve().parents[1]
FETCH_SCRIPT = SKILL_DIR / "scripts" / "fetch_arxiv_source.py"
VALIDATE_SCRIPT = SKILL_DIR / "scripts" / "validate_pdf.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


fetch_mod = _load_module("arxiv_paper_ja_fetch", FETCH_SCRIPT)
validate_mod = _load_module("arxiv_paper_ja_validate", VALIDATE_SCRIPT)


def _make_tar_gz(entries: list[tuple[str, bytes | str, int]]) -> bytes:
    """Create an in-memory tar.gz archive.

    entries: list of (name, content_or_linkname, tarfile_type)
    """
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, payload, mtype in entries:
            info = tarfile.TarInfo(name=name)
            info.type = mtype
            if mtype in (tarfile.SYMTYPE, tarfile.LNKTYPE):
                assert isinstance(payload, str)
                info.linkname = payload
                tar.addfile(info)
            else:
                raw = payload if isinstance(payload, bytes) else payload.encode("utf-8")
                info.size = len(raw)
                tar.addfile(info, io.BytesIO(raw))
    return buf.getvalue()


class FetchArxivSourceTests(unittest.TestCase):
    def test_parse_arxiv_id_variants(self):
        cases = [
            ("2208.11970", "2208.11970"),
            ("arXiv:2305.14314", "2305.14314"),
            ("https://arxiv.org/abs/2208.11970", "2208.11970"),
            ("https://arxiv.org/abs/2208.11970v2/", "2208.11970v2"),
            ("https://arxiv.org/pdf/1706.03762.pdf", "1706.03762"),
            ("https://arxiv.org/html/2305.14314v1", "2305.14314v1"),
            ("https://arxiv.org/src/1807.02582", "1807.02582"),
            ("hep-th/9901001", "hep-th/9901001"),
            ("https://arxiv.org/abs/math.DG/0601234v2", "math.DG/0601234v2"),
            ("https://arxiv.org/abs/2208.11970?utm_source=feed#abstract", "2208.11970"),
            ("https://arxiv.org/pdf/1706.03762.pdf?download=1", "1706.03762"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(fetch_mod.parse_arxiv_id(raw), expected)

    def test_parse_arxiv_id_rejects_invalid_inputs(self):
        for bad in ("", "https://example.com/paper.pdf", "1234", "arxiv.org/abs/not-an-id"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    fetch_mod.parse_arxiv_id(bad)

    def test_safe_extract_tar_extracts_valid_archive(self):
        archive = _make_tar_gz(
            [
                ("main.tex", b"\\documentclass{article}\n", tarfile.REGTYPE),
                ("sections/intro.tex", b"Hello\n", tarfile.REGTYPE),
            ]
        )
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "src"
            dest.mkdir()
            fetch_mod.safe_extract_tar(archive, dest)
            self.assertEqual((dest / "main.tex").read_bytes(), b"\\documentclass{article}\n")
            self.assertEqual((dest / "sections" / "intro.tex").read_bytes(), b"Hello\n")

    def test_safe_extract_tar_rejects_unsafe_members(self):
        unsafe_archives = [
            ("absolute", [("/etc/passwd", b"x", tarfile.REGTYPE)]),
            ("traversal", [("../escape.tex", b"x", tarfile.REGTYPE)]),
            ("nested_traversal", [("sub/../../escape.tex", b"x", tarfile.REGTYPE)]),
            ("symlink", [("link.tex", "/etc/passwd", tarfile.SYMTYPE)]),
            ("hardlink", [("hard.tex", "main.tex", tarfile.LNKTYPE)]),
            ("fifo", [("pipe.tex", b"", tarfile.FIFOTYPE)]),
        ]
        for label, entries in unsafe_archives:
            with self.subTest(case=label):
                archive = _make_tar_gz(entries)
                with tempfile.TemporaryDirectory() as tmp:
                    dest = Path(tmp) / "src"
                    dest.mkdir()
                    with self.assertRaises(ValueError):
                        fetch_mod.safe_extract_tar(archive, dest)
                    self.assertEqual(list(dest.rglob("*")), [])

    def test_main_extracts_tar_and_writes_metadata(self):
        archive = _make_tar_gz([("main.tex", b"\\begin{document}\\end{document}\n", tarfile.REGTYPE)])

        def fake_download(url: str) -> bytes:
            if "api/query" in url:
                return b"<feed/>"
            if "/abs/" in url:
                return b"<html>license</html>"
            return archive

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "out"
            stdout = io.StringIO()
            with (
                mock.patch.object(fetch_mod, "download", side_effect=fake_download),
                mock.patch.object(sys, "argv", ["fetch_arxiv_source.py", "2208.11970", "--output", str(out_dir)]),
                contextlib.redirect_stdout(stdout),
            ):
                fetch_mod.main()

            self.assertEqual((out_dir / "metadata.xml").read_bytes(), b"<feed/>")
            self.assertEqual((out_dir / "abs.html").read_bytes(), b"<html>license</html>")
            self.assertEqual((out_dir / "source" / "main.tex").read_bytes(), b"\\begin{document}\\end{document}\n")
            self.assertIn("arXiv ID: 2208.11970", stdout.getvalue())

    def test_main_falls_back_to_single_tex_on_non_tar_source(self):
        tex_bytes = b"\\documentclass{article}\\begin{document}Single file\\end{document}\n"

        def fake_download(url: str) -> bytes:
            if "e-print" in url:
                return tex_bytes
            return b"ok"

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "out"
            with (
                mock.patch.object(fetch_mod, "download", side_effect=fake_download),
                mock.patch.object(sys, "argv", ["fetch_arxiv_source.py", "1807.02582", "--output", str(out_dir)]),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                fetch_mod.main()

            self.assertEqual((out_dir / "source" / "source.tex").read_bytes(), tex_bytes)

    def test_main_decompresses_single_gzipped_tex_instead_of_writing_binary(self):
        tex_bytes = b"\\documentclass{article}\\begin{document}Gzipped TeX\\end{document}\n"
        gz_bytes = gzip.compress(tex_bytes)

        def fake_download(url: str) -> bytes:
            if "e-print" in url:
                return gz_bytes
            return b'<a href="http://arxiv.org/licenses/nonexclusive-distrib/1.0/">arXiv license</a>'

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "out"
            stdout = io.StringIO()
            with (
                mock.patch.object(fetch_mod, "download", side_effect=fake_download),
                mock.patch.object(sys, "argv", ["fetch_arxiv_source.py", "1807.02582", "--output", str(out_dir)]),
                contextlib.redirect_stdout(stdout),
            ):
                fetch_mod.main()

            self.assertEqual((out_dir / "source" / "source.tex").read_bytes(), tex_bytes)
            lic = json.loads((out_dir / "license.json").read_text(encoding="utf-8"))
            self.assertEqual(lic["public_redistribution"], "forbidden")
            self.assertEqual(lic["private_use_translation"], "allowed")
            self.assertIn("nonexclusive-distrib", lic["url"])
            self.assertIn("Source kind: single_tex_gz", stdout.getvalue())

    def test_main_saves_pdf_eprint_as_source_pdf_not_tex(self):
        pdf_bytes = b"%PDF-1.5\nfake pdf payload"

        def fake_download(url: str) -> bytes:
            if "e-print" in url:
                return pdf_bytes
            return b'<a href="https://creativecommons.org/licenses/by/4.0/">CC BY 4.0</a>'

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "out"
            stdout = io.StringIO()
            with (
                mock.patch.object(fetch_mod, "download", side_effect=fake_download),
                mock.patch.object(sys, "argv", ["fetch_arxiv_source.py", "2208.11970", "--output", str(out_dir)]),
                contextlib.redirect_stdout(stdout),
            ):
                fetch_mod.main()

            self.assertEqual((out_dir / "source" / "source.pdf").read_bytes(), pdf_bytes)
            self.assertFalse((out_dir / "source" / "source.tex").exists())
            lic = json.loads((out_dir / "license.json").read_text(encoding="utf-8"))
            self.assertEqual(lic["public_redistribution"], "allowed")
            self.assertIn("Source kind: pdf", stdout.getvalue())

    def test_safe_extract_tar_enforces_member_and_size_limits(self):
        archive = _make_tar_gz(
            [
                ("a.tex", b"a" * 64, tarfile.REGTYPE),
                ("b.tex", b"b" * 64, tarfile.REGTYPE),
            ]
        )
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "src"
            dest.mkdir()
            with self.assertRaises(ValueError):
                fetch_mod.safe_extract_tar(archive, dest, max_members=1)
            with self.assertRaises(ValueError):
                fetch_mod.safe_extract_tar(archive, dest, max_bytes=100)
            self.assertEqual(list(dest.rglob("*")), [])

    def test_safe_decompress_gzip_enforces_size_limit(self):
        payload = gzip.compress(b"x" * 200)
        self.assertEqual(len(fetch_mod.safe_decompress_gzip(payload, max_bytes=200)), 200)
        with self.assertRaises(ValueError):
            fetch_mod.safe_decompress_gzip(payload, max_bytes=100)

    def test_extract_source_payload_rejects_corrupt_tar_gz_instead_of_writing_tex(self):
        # ustar ヘッダを持つが破損した tar を gzip 圧縮したもの
        fake_tar = bytearray(512)
        fake_tar[257:262] = b"ustar"
        gz_corrupt = gzip.compress(bytes(fake_tar))
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "src"
            dest.mkdir()
            with self.assertRaises(ValueError):
                fetch_mod.extract_source_payload(gz_corrupt, dest)
            self.assertFalse((dest / "source.tex").exists())

    def test_extract_license_classifies_all_known_licenses(self):
        cases = [
            (b'href="https://creativecommons.org/publicdomain/zero/1.0/"', "allowed"),
            (b'href="https://creativecommons.org/licenses/by/4.0/"', "allowed"),
            (b'href="https://creativecommons.org/licenses/by-sa/4.0/"', "allowed"),
            (b'href="https://creativecommons.org/licenses/by-nc/4.0/"', "noncommercial_only"),
            (b'href="https://creativecommons.org/licenses/by-nc-sa/4.0/"', "noncommercial_only"),
            (b'href="https://creativecommons.org/licenses/by-nd/4.0/"', "forbidden"),
            (b'href="https://creativecommons.org/licenses/by-nc-nd/4.0/"', "forbidden"),
            (b'href="http://arxiv.org/licenses/nonexclusive-distrib/1.0/"', "forbidden"),
            (b"<html>no license link</html>", "unknown"),
        ]
        for html, expected in cases:
            with self.subTest(expected=expected, html=html):
                lic = fetch_mod.extract_license(html)
                self.assertEqual(lic["public_redistribution"], expected)
                self.assertEqual(lic["private_use_translation"], "allowed")

    def test_extract_license_prefers_abs_license_block_over_body_links(self):
        html = (
            b'<blockquote class="abstract">See dataset under '
            b'<a href="https://creativecommons.org/licenses/by/4.0/">CC BY</a></blockquote>'
            b'<div class="abs-license"><a rel="license" '
            b'href="http://arxiv.org/licenses/nonexclusive-distrib/1.0/">arXiv</a></div>'
        )
        lic = fetch_mod.extract_license(html)
        self.assertEqual(lic["public_redistribution"], "forbidden")
        self.assertIn("nonexclusive-distrib", lic["url"])


class ValidatePdfTests(unittest.TestCase):
    def _run_validate(
        self,
        pdf_path: Path,
        *,
        pdfinfo_out: str = "Title: Demo\nPages:          12\n",
        extracted_text: str | None = None,
        log_path: Path | None = None,
        text_output: Path | None = None,
        tex_path: Path | None = None,
        strict_tex: bool = False,
    ) -> tuple[int, str, str]:
        body = extracted_text if extracted_text is not None else ("日本語の論文本文テスト。" * 20)

        def fake_subprocess_run(cmd, **kwargs):
            if cmd[0] == "pdftotext":
                Path(cmd[2]).write_text(body, encoding="utf-8")
            return mock.Mock(returncode=0, stdout="")

        argv = ["validate_pdf.py", str(pdf_path)]
        if log_path is not None:
            argv += ["--log", str(log_path)]
        if text_output is not None:
            argv += ["--text-output", str(text_output)]
        if tex_path is not None:
            argv += ["--tex", str(tex_path)]
        if strict_tex:
            argv += ["--strict-tex"]

        stdout = io.StringIO()
        code = 0
        exit_msg = ""
        with (
            mock.patch.object(validate_mod, "run", return_value=pdfinfo_out),
            mock.patch.object(validate_mod.subprocess, "run", side_effect=fake_subprocess_run),
            mock.patch.object(sys, "argv", argv),
            contextlib.redirect_stdout(stdout),
        ):
            try:
                validate_mod.main()
            except SystemExit as exc:
                code = exc.code if isinstance(exc.code, int) else 2
                exit_msg = str(exc.code) if isinstance(exc.code, str) else ""
        return code, stdout.getvalue(), exit_msg

    def test_missing_pdf_raises_system_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.pdf"
            with mock.patch.object(sys, "argv", ["validate_pdf.py", str(missing)]):
                with self.assertRaises(SystemExit) as ctx:
                    validate_mod.main()
            self.assertIn("PDF がありません", str(ctx.exception))

    def test_valid_pdf_and_clean_log_succeed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf = root / "main-ja.pdf"
            pdf.write_bytes(b"%PDF-1.7\n")
            log = root / "main-ja.log"
            log.write_text("Output written on main-ja.pdf (12 pages).\n", encoding="utf-8")
            out_txt = root / "custom.txt"

            code, out, _ = self._run_validate(pdf, log_path=log, text_output=out_txt)
            self.assertEqual(code, 0)
            self.assertIn("pages=12", out)
            self.assertIn("fatal_log_issues=none", out)
            self.assertTrue(out_txt.is_file())

    def test_rejects_short_text_or_replacement_char_or_zero_pages(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "main-ja.pdf"
            pdf.write_bytes(b"%PDF-1.7\n")

            code, _, msg = self._run_validate(pdf, pdfinfo_out="Pages: 0\n")
            self.assertNotEqual(code, 0)
            self.assertIn("ページ数", msg)

            code, _, msg = self._run_validate(pdf, extracted_text="short")
            self.assertNotEqual(code, 0)
            self.assertIn("十分な本文テキスト", msg)

            code, _, msg = self._run_validate(pdf, extracted_text=("あ" * 120) + "\ufffd")
            self.assertNotEqual(code, 0)
            self.assertIn("U+FFFD", msg)

    def test_detects_fatal_tex_log_issues(self):
        cases = [
            ("missing glyph", "Missing character: There is no 漢字 in font cmr10!"),
            ("undefined citation", "LaTeX Warning: Citation `vaswani2017' on page 1 undefined."),
            ("undefined reference", "LaTeX Warning: There were undefined references."),
            ("fatal TeX error", "! Undefined control sequence.\nl.42 \\foo"),
            ("fatal TeX error", "! LaTeX Error: Command \\x already defined."),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf = root / "main-ja.pdf"
            pdf.write_bytes(b"%PDF-1.7\n")
            for expected_name, log_body in cases:
                with self.subTest(issue=expected_name, log=log_body):
                    log = root / "main-ja.log"
                    log.write_text(log_body, encoding="utf-8")
                    code, out, _ = self._run_validate(pdf, log_path=log)
                    self.assertEqual(code, 1)
                    self.assertIn(expected_name, out)

    def test_missing_log_exits_with_clear_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf = root / "main-ja.pdf"
            pdf.write_bytes(b"%PDF-1.7\n")
            code, _, msg = self._run_validate(pdf, log_path=root / "nope.log")
            self.assertNotEqual(code, 0)
            self.assertIn("TeX ログがありません", msg)

    def test_reports_overfull_hbox_count_without_failing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf = root / "main-ja.pdf"
            pdf.write_bytes(b"%PDF-1.7\n")
            log = root / "main-ja.log"
            log.write_text(
                "Overfull \\hbox (4.2pt too wide) in paragraph at lines 10--12\n"
                "Overfull \\hbox (1.1pt too wide) in paragraph at lines 30--31\n",
                encoding="utf-8",
            )
            code, out, _ = self._run_validate(pdf, log_path=log)
            self.assertEqual(code, 0)
            self.assertIn("overfull_hbox=2", out)

    def test_tex_audit_checks_env_balance_inputs_and_untranslated_math_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf = root / "main-ja.pdf"
            pdf.write_bytes(b"%PDF-1.7\n")
            parts = root / "parts"
            parts.mkdir()
            (parts / "p01.tex").write_text(
                "% \\begin{align} comment ignored\n"
                "\\begin{comment}\n"
                "$x \\text{ where } y$\n"
                "\\end{comment}\n"
                "\\begin{equation}\n"
                "x = y \\quad \\text{ここで } y > 0\n"
                "\\end{equation}\n",
                encoding="utf-8",
            )
            main_tex = root / "main-ja.tex"
            main_tex.write_text(
                "\\documentclass{ltjsarticle}\n"
                "\\begin{document}\n"
                "\\input{parts/p01}\n"
                "\\end{document}\n",
                encoding="utf-8",
            )
            code, out, _ = self._run_validate(pdf, tex_path=main_tex, strict_tex=True)
            self.assertEqual(code, 0)
            self.assertIn("tex_env_issues=none", out)
            self.assertIn("tex_math_english_warnings=0", out)

            # Untranslated English in \text{...} -> warning (fails only with --strict-tex)
            (parts / "p01.tex").write_text("$x \\text{ where } y \\mbox{ such that } z$\n", encoding="utf-8")
            code, out, _ = self._run_validate(pdf, tex_path=main_tex)
            self.assertEqual(code, 0)
            self.assertIn("tex_math_english_warnings=2", out)
            code_strict, _, _ = self._run_validate(pdf, tex_path=main_tex, strict_tex=True)
            self.assertEqual(code_strict, 1)

            # Unbalanced body environment -> warning by default, fatal under --strict-tex
            (parts / "p01.tex").write_text("\\begin{align}\nx = 1\n", encoding="utf-8")
            code_unbal, out_unbal, _ = self._run_validate(pdf, tex_path=main_tex)
            self.assertEqual(code_unbal, 0)
            self.assertIn("unbalanced", out_unbal)
            code_unbal_strict, _, _ = self._run_validate(pdf, tex_path=main_tex, strict_tex=True)
            self.assertEqual(code_unbal_strict, 1)

            # Missing \end{document} -> always fatal
            main_tex.write_text("\\begin{document}\nhello\n", encoding="utf-8")
            code_doc, out_doc, _ = self._run_validate(pdf, tex_path=main_tex)
            self.assertEqual(code_doc, 1)
            self.assertIn("document count", out_doc)

    def test_tex_audit_ignores_preamble_macros_and_verbatim_environments(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf = root / "main-ja.pdf"
            pdf.write_bytes(b"%PDF-1.7\n")
            main_tex = root / "main-ja.tex"
            main_tex.write_text(
                "\\documentclass{ltjsarticle}\n"
                "\\def\\be{\\begin{equation}}\n"
                "\\def\\bea{\\begin{eqnarray}}\n"
                "\\def\\ee{\\end{equation}}\n"
                "\\def\\eea{\\end{eqnarray}}\n"
                "\\begin{document}\n"
                "\\begin{verbatim}\n"
                "\\begin{unclosed_sample}\n"
                "\\end{verbatim}\n"
                "\\end{document}\n",
                encoding="utf-8",
            )
            code, out, _ = self._run_validate(pdf, tex_path=main_tex, strict_tex=True)
            self.assertEqual(code, 0)
            self.assertIn("tex_env_issues=none", out)

    def test_tex_audit_skips_unsafe_or_cyclic_inputs_and_strict_fails_on_input_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "work"
            root.mkdir()
            (Path(tmp) / "outside.tex").write_text("\\begin{align}\n", encoding="utf-8")
            pdf = root / "main-ja.pdf"
            pdf.write_bytes(b"%PDF-1.7\n")
            main_tex = root / "main-ja.tex"
            main_tex.write_text(
                "\\begin{document}\n"
                "\\input{../outside}\n"
                "\\input{main-ja}\n"
                "\\end{document}\n",
                encoding="utf-8",
            )
            code, out, _ = self._run_validate(pdf, tex_path=main_tex)
            self.assertEqual(code, 0)
            self.assertIn("tex_env_issues=none", out)
            self.assertIn("tex_input_warnings=1", out)
            self.assertIn("tex_math_english_warnings=0", out)
            code_strict, _, _ = self._run_validate(pdf, tex_path=main_tex, strict_tex=True)
            self.assertEqual(code_strict, 1)

    def test_strict_tex_without_tex_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "main-ja.pdf"
            pdf.write_bytes(b"%PDF-1.7\n")
            code, _, msg = self._run_validate(pdf, strict_tex=True)
            self.assertNotEqual(code, 0)
            self.assertIn("--tex", msg)


class SkillContractTests(unittest.TestCase):
    def test_skill_links_and_scripts_exist(self):
        skill_md = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("name: arxiv-paper-ja", skill_md)
        for rel in re.findall(r"\]\((references/[^)]+)\)", skill_md):
            self.assertTrue((SKILL_DIR / rel).is_file(), f"Missing referenced file: {rel}")
        for script_name in ("fetch_arxiv_source.py", "validate_pdf.py"):
            self.assertTrue((SKILL_DIR / "scripts" / script_name).is_file())
            self.assertIn(script_name, skill_md)

    def test_evals_and_trigger_evals_are_valid(self):
        evals = json.loads((SKILL_DIR / "evals" / "evals.json").read_text(encoding="utf-8"))
        self.assertEqual(evals["skill_name"], "arxiv-paper-ja")
        self.assertGreaterEqual(len(evals["evals"]), 5)

        triggers = json.loads((SKILL_DIR / "evals" / "trigger-evals.json").read_text(encoding="utf-8"))
        self.assertTrue(any(item["should_trigger"] is True for item in triggers))
        self.assertTrue(any(item["should_trigger"] is False for item in triggers))


if __name__ == "__main__":
    unittest.main()
