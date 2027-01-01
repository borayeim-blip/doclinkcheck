# DocLinkCheck

**Find broken local Markdown links before publishing your documentation.**

DocLinkCheck is an offline, dependency-free Python CLI for repositories and docs. It scans Markdown files, validates local destinations, and returns a useful CI exit code. It never requests remote URLs.

## Install

Python 3.10+ and Git are required for repository installation.

```sh
python -m pip install git+https://github.com/borayeim-blip/doclinkcheck.git
doclinkcheck --version
```

Or use a local checkout: `python -m pip install .`.

## Usage

```sh
doclinkcheck .
doclinkcheck docs --format json -o links.json
doclinkcheck examples/valid
```

Sample output:

```text
"guide.md":3: missing -> "missing.md"
Documents: 1 | Checked: 2 | Skipped: 1 | Broken: 1
```

The root defaults to the current directory. By default, the CLI prints a deterministic text report; `--format json` produces `doclinkcheck/v1` JSON. Use `-o FILE` to create a new output file; existing files are never overwritten. Text and JSON diagnostics use only root-relative paths; unsafe destinations are not echoed.

Exit codes:

- `0`: no broken checked links.
- `1`: at least one missing or unsafe local destination (report still generated).
- `2`: invalid arguments, scan/read/output failure, malformed UTF-8, or a resource limit exceeded.

## Supported Markdown syntax

- Single-line inline links `[guide](guide.md)` and images `![logo](logo.png)`.
- Escaped punctuation, balanced parentheses in destinations, angle-bracket paths with spaces, and optional single-line titles.
- Single-line reference definitions `[guide]: docs/guide.md` (checked even when unused). Reference uses themselves are not resolved or counted separately.
- Skips fenced backtick/tilde code, matching single-line inline code spans, standalone indented code lines, and HTML comments.

Links resolve relative to the source document. Existing regular files and directories count as valid. Percent-encoded paths are decoded once as UTF-8. URL query strings and fragments are ignored; fragment-only or query-only links are skipped. **Anchor existence is not checked** (including same-page fragments). Remote and other URI schemes are skipped without networking. Absolute filesystem paths, `file:` URLs, path escapes outside root, Windows ambiguous paths, and symlinks/reparse points are reported instead of followed. A percent-encoded absolute path or traversal is also rejected when outside the root.

This is a deliberately bounded Markdown subset, not a full CommonMark parser. It does not parse HTML `<a>` tags, autolinks, multiline link destinations or titles, fenced code nested inside blockquotes/list containers, multiline code spans, arbitrary extension syntax, or verify unresolved reference labels. Some complex inline/nested Markdown may be omitted or be flagged conservatively. Redirects, docs routing conventions, anchor validity, and remote links are out of scope. A passing check means only that the supported local destinations observed exist.

## Safety and limits

- Recurses through `.md` and `.markdown` files, excluding dot-prefixed entries, common VCS, dependency, build and cache directories; symlink/reparse-point documents and directories are skipped. Symlink destinations in links are flagged. No file contents other than Markdown sources are read.
- POSIX directory/file opening uses descriptor-relative no-follow flags where available. Other systems perform metadata checks before opening; no portable guarantee against hostile concurrent filesystem mutation. Scan trusted, stable local directories only. Network-style UNC roots are rejected; avoid network-mounted filesystems.
- 2 MiB per Markdown file; 64 MiB total; 5,000 documents; 100,000 scanned filesystem entries; 100,000 found links; 8,192 characters per source line. Exceeding a limit returns exit 2 rather than an incomplete success.
- Report diagnostics reveal relative Markdown source paths and safe normalized missing link paths. Filenames can contain sensitive information: review output before sharing.

## Development

```sh
python -m venv .venv
# Activate the environment for your OS, then:
python -m pip install .
python -m unittest discover -s tests -v
```

CI installs and tests the package on Linux, macOS and Windows with Python 3.10/3.12. MIT license, YEIM BORA.
