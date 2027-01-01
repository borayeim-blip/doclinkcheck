import json
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from doclinkcheck.cli import CheckError, check, extract_links, path_parts, root_path, text_report


class ParsingTests(unittest.TestCase):
    def targets(self, markdown):
        return [(link.line, link.target) for link in extract_links(markdown)]

    def test_inline_links_images(self):
        self.assertEqual(self.targets('[a](a.md) ![image](x.png)\n[b](b.md)'), [(1, 'a.md'), (1, 'x.png'), (2, 'b.md')])

    def test_balanced_spaces_titles(self):
        sample = '[label](<file name.md> "title") [x](folder/(name).md) [x](paren\\(x\\).md \'title\')'
        self.assertEqual(self.targets(sample), [(1, 'file name.md'), (1, 'folder/(name).md'), (1, 'paren(x).md')])

    def test_reference_definitions(self):
        self.assertEqual(self.targets('[label]: docs/page.md "Title"\n[x][label]\n[unused]: <space file.md>'), [(1, 'docs/page.md'), (3, 'space file.md')])

    def test_fences(self):
        text = '[real](yes.md)\n````markdown\n```\n[ignored](missing.md)\n````\n~~~\n[x](no.md)\n~~~\n[real](ok.md)'
        self.assertEqual(self.targets(text), [(1, 'yes.md'), (9, 'ok.md')])

    def test_inline_code_and_escaped_brackets(self):
        text = '`[fake](bad.md)` ``x ` [fake](bad2.md)`` [real](a.md) \\[no](missing.md)\n    [code](bad3.md)'
        self.assertEqual(self.targets(text), [(1, 'a.md')])

    def test_comments_and_real_link(self):
        text = '<!-- [fake](no.md)\n [no](no.md) --> [real](yes.md)\n[real](yes2.md) <!-- [bad](bad.md) -->'
        self.assertEqual(self.targets(text), [(2, 'yes.md'), (3, 'yes2.md')])

    def test_invalid_markdown_ignored(self):
        self.assertEqual(self.targets('[bad](oops.md\n[bad](a.md unquoted title)\n[bad](<missing>z)'), [])

    def test_line_limit(self):
        with patch("doclinkcheck.cli.MAX_LINE_CHARS", 16):
            with self.assertRaises(CheckError):
                self.targets("x" * 17)

    def test_network_style_root(self):
        with self.assertRaises(CheckError):
            root_path("//server/share")

    def test_empty_and_fragments(self):
        self.assertEqual(self.targets('[empty]() [here](#a) [x](a.md#section)'), [(1, ''), (1, '#a'), (1, 'a.md#section')])

    def test_paths_resolution(self):
        relative = PurePosixPath('docs/guide.md')
        self.assertEqual(path_parts(relative, '../README.md#anchor'), (['README.md'], None))
        self.assertEqual(path_parts(relative, 'my%20page.md?q=1'), (['docs', 'my page.md'], None))
        self.assertEqual(path_parts(relative, 'hash%23tag.md'), (['docs', 'hash#tag.md'], None))
        self.assertEqual(path_parts(relative, '../'), ([], None))

    def test_ignored_uri_schemes(self):
        for url in ('https://example.org', '//example.org/a', 'mailto:me@example.org', 'data:image/png;base64,abc', '#a', '?a=1', ''):
            self.assertEqual(path_parts(PurePosixPath('README.md'), url), (None, None))

    def test_unsafe_paths_and_encoded_traversal(self):
        for url in ('/etc/passwd', '%2Fetc/passwd', 'file:///etc/passwd', 'C:/secret', 'C%3A/secret', '\\\\server\\share', 'a%00.md', 'NUL.txt', 'x. ', 'file%5Cname'):
            self.assertEqual(path_parts(PurePosixPath('README.md'), url), (None, 'unsafe_path'), url)
        for url in ('../secret', '%2e%2e/secret', '%2e%2e%2fsecret'):
            self.assertEqual(path_parts(PurePosixPath('README.md'), url), (None, 'outside_root'), url)
        for url in ('bad%xx', 'bad%FF'):
            self.assertEqual(path_parts(PurePosixPath('README.md'), url), (None, 'invalid_encoding'), url)


class ScanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = self.base / 'repo'
        self.root.mkdir()
        (self.root / 'docs').mkdir()
        self.write('README.md', '[Guide](docs/guide.md)\n[Bad](not-found.md)\n[Remote](https://example.org)\n[Same](#top)')
        self.write('docs/guide.md', '[Home](../README.md)\n[Asset](a%20b.png#unused)')
        self.write('docs/a b.png', 'DO NOT READ THIS AS MARKDOWN')

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, text):
        (self.root / name).write_text(text, encoding='utf-8')

    def result(self):
        return check(root_path(str(self.root)))

    def test_summary_and_order(self):
        result = self.result()
        self.assertEqual((result['documents'], result['links'], result['checked'], result['skipped'], result['broken']), (2, 6, 4, 2, 1))
        self.assertEqual(result['failures'], [{'document':'README.md','line':2,'reason':'missing','target':'not-found.md'}])
        self.assertEqual(result, self.result())
        self.assertNotIn(str(self.base), text_report(result))

    def test_filter_build_and_hidden(self):
        for name in ('.git', 'node_modules', 'build', '.hidden'):
            (self.root / name).mkdir()
            self.write(name + '/hidden.md', '[missing](bad.md)')
        self.assertEqual(self.result()['documents'], 2)

    def symlink(self, target, link, directory=False):
        try:
            link.symlink_to(target, target_is_directory=directory)
        except (OSError, NotImplementedError):
            self.skipTest('Symlinks unavailable on this platform')

    def test_symlinks_not_read_or_followed(self):
        outside = self.base / 'private'
        outside.mkdir()
        (outside / 'outside.md').write_text('[private](should-not-read.md)', encoding='utf-8')
        self.symlink(outside, self.root / 'external', True)
        self.symlink(outside / 'outside.md', self.root / 'outside.md')
        self.write('README.md', '[link](external/outside.md) [doc](outside.md)')
        result = self.result()
        self.assertEqual(result['documents'], 2)
        self.assertEqual([f['reason'] for f in result['failures']], ['link_not_followed','link_not_followed'])
        self.assertNotIn('should-not-read', text_report(result))

    def test_root_symlink_rejected(self):
        self.symlink(self.root, self.base / 'alias', True)
        with self.assertRaises(CheckError):
            root_path(str(self.base / 'alias'))

    def test_root_escape_no_echo(self):
        self.write('README.md', '[absolute](/TOP_SECRET) [outside](../TOP_SECRET)')
        result = self.result()
        self.assertEqual(result['broken'], 2)
        self.assertNotIn('TOP_SECRET', text_report(result))

    def test_utf8_and_limits(self):
        self.write('README.md', 'abcde')
        with patch('doclinkcheck.cli.MAX_FILE_BYTES', 4):
            with self.assertRaises(CheckError):
                self.result()
        (self.root / 'README.md').write_bytes(b'\xff')
        with self.assertRaises(CheckError):
            self.result()

    def test_entry_file_link_limits(self):
        for name in ('MAX_ENTRIES', 'MAX_FILES', 'MAX_LINKS'):
            with patch('doclinkcheck.cli.' + name, 1):
                with self.assertRaises(CheckError):
                    self.result()

    def test_bom_unicode(self):
        (self.root / 'README.md').write_bytes('\ufeff[Khmer](docs/អាន.md)'.encode('utf-8'))
        self.write('docs/អាន.md', '# សួស្តី')
        # The nested guide's unrelated valid links still exist.
        self.assertEqual(self.result()['broken'], 0)

    def invoke(self, *args):
        return subprocess.run([sys.executable, '-m', 'doclinkcheck', *map(str,args)], cwd=self.base, capture_output=True, text=True, timeout=20)

    def test_cli_version_broken_and_success(self):
        self.assertEqual(self.invoke('--version').stdout.strip(), '0.1.0')
        r = self.invoke(self.root, '--format', 'json')
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(json.loads(r.stdout)['broken'],1)
        self.write('README.md', '[Guide](docs/guide.md)')
        self.assertEqual(self.invoke(self.root).returncode, 0)

    def test_cli_output_no_overwrite(self):
        dest = self.base / 'result.json'
        r = self.invoke(self.root, '--format', 'json', '-o', dest)
        self.assertEqual(r.returncode,1)
        original = dest.read_bytes()
        self.assertEqual(self.invoke(self.root, '-o', dest).returncode,2)
        self.assertEqual(dest.read_bytes(),original)

    def test_cli_bad_root(self):
        r = self.invoke(self.base / 'no-root')
        self.assertEqual(r.returncode, 2)
        self.assertNotIn(str(self.base), r.stderr)


if __name__ == '__main__':
    unittest.main()
