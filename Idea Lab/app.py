"""
app.py — Flask backend for the Huffman Compression web app.

IMPORTANT CONTEXT (read before touching anything below):
The compiled C program (huffman_project) is NOT a command-line tool. Its
`main()` takes no arguments at all — it is an interactive, menu-driven
program that reads choices and file paths from stdin and prints results
to stdout. The previous version of this file called it like a CLI
(`huffman_project.exe -c src dst`), which the C program simply ignores,
so it would sit there waiting on stdin forever (or exit immediately if
stdin was closed) — hence the random hangs / failures / silent freezes.

The fix: we "drive" the program by writing the exact sequence of menu
keystrokes it expects to stdin (via subprocess `input=`), let it run to
completion, then parse the plain-text report it prints to stdout with
regular expressions. The C source itself is never touched or rebuilt.

NEW: The compress route now also selects menu option "6" (Display
Huffman Tree) in the same interactive session used to build the tree,
so the ASCII-art tree that huffman.c's display_huffman_tree() already
prints can be scraped and sent back to the frontend alongside the
existing stats and code table. No new tree logic is introduced here —
this only captures output the C program was already generating.
"""

import json
import os
import platform
import re
import shutil
import subprocess
import tempfile

from flask import Flask, jsonify, request, send_file, send_from_directory
from flask_cors import CORS

# --------------------------------------------------------------------------
# App setup
# --------------------------------------------------------------------------

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

app = Flask(__name__, static_folder=None)
# Expose our custom stats header so the browser's fetch() can read it
# cross-origin (needed if the frontend is ever served from a different
# origin/port than the API).
CORS(app, expose_headers=["X-Stats"])

MAX_FILE_SIZE = 25 * 1024 * 1024  # 25 MB — generous for a class demo
app.config["MAX_CONTENT_LENGTH"] = MAX_FILE_SIZE + (1 * 1024 * 1024)

SUBPROCESS_TIMEOUT = 45  # seconds


# --------------------------------------------------------------------------
# Locate the compiled executable (never modified, only invoked)
# --------------------------------------------------------------------------

def _find_executable():
    candidates = ["huffman_project", "huffman_project.exe", "a.out"]
    for name in candidates:
        path = os.path.join(BASE_DIR, name)
        if os.path.isfile(path):
            if platform.system() == "Windows" or os.access(path, os.X_OK):
                return path
    return None


EXECUTABLE = _find_executable()


# --------------------------------------------------------------------------
# Core helper: drive the interactive CLI
# --------------------------------------------------------------------------

def run_huffman(lines, timeout=SUBPROCESS_TIMEOUT):
    """
    Feed `lines` (a list of strings, one per prompt the program will read)
    to the interactive huffman_project process and return its full
    (stdout, stderr, returncode). We close stdin after the last line,
    which makes the program's main-menu fgets() return NULL and exit
    cleanly — no need to explicitly select "Exit".
    """
    if not EXECUTABLE:
        raise RuntimeError(
            "Huffman executable not found next to app.py. "
            "Build it first with `make` (see README.md)."
        )

    stdin_data = "\n".join(lines) + "\n"

    env = dict(os.environ)
    env["TERM"] = "xterm"  # keeps the program's clear_screen() calls quiet

    try:
        result = subprocess.run(
            [EXECUTABLE],
            input=stdin_data,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=BASE_DIR,
            env=env,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            "The Huffman engine did not respond in time. "
            "Try a smaller file."
        ) from exc
    except OSError as exc:
        raise RuntimeError(f"Could not start the Huffman engine: {exc}") from exc

    return result.stdout, result.stderr, result.returncode


def _first_error(stdout_text):
    """The C program prints its own failures as lines starting with
    '[ERROR]'. Surface the first one as a human-readable message."""
    for line in stdout_text.splitlines():
        line = line.strip()
        if line.startswith("[ERROR]"):
            return line[len("[ERROR]"):].strip()
    return None


# --------------------------------------------------------------------------
# Output parsers — all regexes are matched against the *exact* printf
# formats used in huffman.c / compression.c / file_handler.c / main.c
# --------------------------------------------------------------------------

def _int(pattern, text, default=0):
    m = re.search(pattern, text)
    return int(m.group(1)) if m else default


def _float(pattern, text, default=0.0):
    m = re.search(pattern, text)
    return float(m.group(1)) if m else default


_CODE_ROW_RE = re.compile(
    r"^\s*\|\s*([^|]+?)\s*\|\s*(-?\d+)\s*\|\s*(\d+)\s*\|\s*([01]+)\s*\|\s*$",
    re.MULTILINE,
)

_FREQ_ROW_RE = re.compile(
    r"^\s*\|\s*([^|]+?)\s*\|\s*(\d+)\s*\|\s*(#+)\s*\|\s*$",
    re.MULTILINE,
)

# Matches the ASCII-art tree block printed by handle_display_tree() /
# display_huffman_tree() in main.c + huffman.c. It sits between the
# "Left branch = 0, Right branch = 1" legend line and the trailing
# "Tree depth (approximate): ..." line, e.g.:
#
#   Legend: [freq] = internal node,  'X'(freq) = leaf node
#   The tree is displayed sideways (root on left, leaves on right).
#   Left branch = 0,  Right branch = 1
#
#   +-- [12]
#       +-- 'a'(5)
#       +-- 'b'(7)
#
#   Tree depth (approximate): based on unique characters = 2
_TREE_BLOCK_RE = re.compile(
    r"Left branch = 0,\s*Right branch = 1\s*\n\n(.*?)\n\n\s*Tree depth",
    re.DOTALL,
)


def parse_compression_stats(text):
    return {
        "originalBytes": _int(r"Original Size\s*:\s*(\d+)\s*bytes", text),
        "payloadBits": _int(r"Payload Bits\s*:\s*(\d+)\s*bits", text),
        "compressedBytes": _int(r"Payload Bytes\s*:\s*(\d+)\s*bytes", text),
        "totalFileBytes": _int(r"Total \.huf Size:\s*(\d+)\s*bytes", text),
        "compressionRatio": _float(r"Compression Ratio\s*:\s*([\d.]+)\s*:\s*1", text),
        "spaceSaving": _float(r"Space Saving\s*:\s*([\d.]+)\s*%", text),
    }


def _clean_char_label(label):
    """The C program pads printable characters *inside* the quotes
    (printf "'%-3c'"), e.g. "'e  '" for the letter e. Collapse that
    internal padding so the UI shows a clean "'e'"."""
    label = label.strip()
    m = re.match(r"^'(.)\s+'$", label)
    if m:
        return f"'{m.group(1)}'"
    return label


def parse_huffman_codes(text):
    codes = {}
    for label, ascii_val, freq, code in _CODE_ROW_RE.findall(text):
        codes[_clean_char_label(label)] = {
            "ascii": int(ascii_val),
            "frequency": int(freq),
            "code": code,
        }
    unique = _int(r"Unique characters:\s*(\d+)", text, default=len(codes))
    avg_len = _float(r"Average code length\s*:\s*([\d.]+)", text)
    return codes, unique, avg_len


def parse_huffman_tree(text):
    """Extract the raw ASCII-art Huffman tree printed by the existing
    display_huffman_tree() function (huffman.c), as surfaced through
    menu option 6 in main.c. Returns None if the tree block wasn't
    found in the CLI output (e.g. tree menu step wasn't run)."""
    m = _TREE_BLOCK_RE.search(text)
    if not m:
        return None
    return m.group(1).rstrip("\n") or None


def parse_file_analysis(text):
    freq_table = {}
    for label, count, _bar in _FREQ_ROW_RE.findall(text):
        freq_table[label.strip()] = int(count)

    return {
        "fileSizeBytes": _int(r"File Size\s*:\s*(\d+)\s*bytes", text),
        "totalCharacters": _int(r"Total Chars\s*:\s*(\d+)", text),
        "uniqueCharacters": _int(r"Unique Chars\s*:\s*(\d+)", text),
        "estimatedCompressionGain": _float(
            r"Est\. Compression Gain\s*:\s*([\d.]+)\s*%", text
        ),
        "frequencyTable": freq_table,
    }


def parse_decompression_result(text):
    return {"restoredSizeBytes": _int(r"Restored Size\s*:\s*(\d+)\s*bytes", text)}


# --------------------------------------------------------------------------
# Small utilities
# --------------------------------------------------------------------------

def _safe_suffix(filename, fallback=""):
    """Return a short, filesystem-safe extension taken from the upload,
    only used cosmetically (so the C program's .txt warning doesn't fire
    needlessly) — never used to build paths that reach the shell."""
    _, ext = os.path.splitext(filename or "")
    ext = re.sub(r"[^A-Za-z0-9.]", "", ext)[:10]
    return ext or fallback


def _error_response(tmp_dir, message, status=500, log=None):
    if log:
        # Full engine transcript goes to the server console for debugging;
        # the client only sees a clean, human-readable message.
        print(f"[huffman] {message}\n--- engine output ---\n{log}\n---------------------")
    shutil.rmtree(tmp_dir, ignore_errors=True)
    return jsonify({"error": message}), status


# --------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------

@app.route("/")
def home():
    return send_from_directory(BASE_DIR, "index.html")


@app.route("/api/health", methods=["GET"])
def health():
    return jsonify(
        {
            "status": "ok" if EXECUTABLE else "missing_executable",
            "executableFound": bool(EXECUTABLE),
            "platform": platform.system(),
        }
    )


@app.route("/api/analyze", methods=["POST"])
def analyze():
    if "file" not in request.files:
        return jsonify(error="No file uploaded"), 400
    file = request.files["file"]
    if not file.filename:
        return jsonify(error="No file selected"), 400

    tmp_dir = tempfile.mkdtemp(prefix="huf_")
    try:
        src_path = os.path.join(tmp_dir, "input" + _safe_suffix(file.filename))
        file.save(src_path)

        size = os.path.getsize(src_path)
        if size == 0:
            return _error_response(tmp_dir, "File is empty.", 400)
        if size > MAX_FILE_SIZE:
            return _error_response(
                tmp_dir,
                f"File too large (max {MAX_FILE_SIZE // (1024 * 1024)} MB).",
                400,
            )

        try:
            stdout, stderr, _code = run_huffman(["", "1", src_path, ""])
        except RuntimeError as exc:
            return _error_response(tmp_dir, str(exc), 503)

        err = _first_error(stdout)
        if err:
            return _error_response(tmp_dir, err, 500, log=stdout[-1500:])

        analysis = parse_file_analysis(stdout)
        analysis["originalFilename"] = file.filename
        analysis["originalSize"] = size
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return jsonify(analysis)
    except Exception as exc:  # noqa: BLE001 — surface as JSON, not an HTML 500 page
        return _error_response(tmp_dir, f"Unexpected server error: {exc}", 500)


@app.route("/api/compress", methods=["POST"])
def compress():
    if "file" not in request.files:
        return jsonify(error="No file uploaded"), 400
    file = request.files["file"]
    if not file.filename:
        return jsonify(error="No file selected"), 400

    tmp_dir = tempfile.mkdtemp(prefix="huf_")
    try:
        src_path = os.path.join(tmp_dir, "input" + _safe_suffix(file.filename))
        file.save(src_path)

        size = os.path.getsize(src_path)
        if size == 0:
            return _error_response(tmp_dir, "File is empty.", 400)
        if size > MAX_FILE_SIZE:
            return _error_response(
                tmp_dir,
                f"File too large (max {MAX_FILE_SIZE // (1024 * 1024)} MB).",
                400,
            )

        dst_path = os.path.join(tmp_dir, "output.huf")

        try:
            # 2 = Compress File, 5 = Display Huffman Codes, 6 = Display
            # Huffman Tree — all in the SAME session, so every step reuses
            # the tree we just built instead of rebuilding anything. This
            # lets us return the code table AND the tree alongside the
            # download in one call.
            stdout, stderr, _code = run_huffman(
                ["", "2", src_path, dst_path, "", "5", "", "6", ""]
            )
        except RuntimeError as exc:
            return _error_response(tmp_dir, str(exc), 503)

        err = _first_error(stdout)
        if err:
            return _error_response(tmp_dir, err, 500, log=stdout[-1500:])

        if not os.path.exists(dst_path):
            return _error_response(
                tmp_dir,
                "Compression finished but no output file was produced.",
                500,
                log=stdout[-1500:],
            )

        stats = parse_compression_stats(stdout)
        codes, unique_chars, avg_len = parse_huffman_codes(stdout)
        tree_text = parse_huffman_tree(stdout)
        stats.update(
            {
                "uniqueCharacters": unique_chars,
                "averageCodeLength": avg_len,
                "huffmanCodes": codes,
                "huffmanTree": tree_text,
                "originalFilename": file.filename,
            }
        )
        if not stats["originalBytes"]:
            stats["originalBytes"] = size

        response = send_file(
            dst_path,
            as_attachment=True,
            download_name=f"{file.filename}.huf",
            mimetype="application/octet-stream",
        )
        response.headers["X-Stats"] = json.dumps(stats)
        # Clean the temp dir only once the file has actually finished
        # streaming to the client (NOT immediately after this function
        # returns) — this is what previously caused flaky downloads.
        response.call_on_close(lambda: shutil.rmtree(tmp_dir, ignore_errors=True))
        return response
    except Exception as exc:  # noqa: BLE001
        return _error_response(tmp_dir, f"Unexpected server error: {exc}", 500)


@app.route("/api/decompress", methods=["POST"])
def decompress():
    if "file" not in request.files:
        return jsonify(error="No file uploaded"), 400
    file = request.files["file"]
    if not file.filename:
        return jsonify(error="No file selected"), 400

    tmp_dir = tempfile.mkdtemp(prefix="huf_")
    try:
        # Always save with a .huf extension regardless of what the browser
        # sent — this sidesteps the CLI's "are you sure? (y/n)" prompt for
        # non-.huf paths, which our fixed stdin script does not answer.
        src_path = os.path.join(tmp_dir, "input.huf")
        file.save(src_path)

        size = os.path.getsize(src_path)
        if size == 0:
            return _error_response(tmp_dir, "File is empty.", 400)
        if size > MAX_FILE_SIZE:
            return _error_response(
                tmp_dir,
                f"File too large (max {MAX_FILE_SIZE // (1024 * 1024)} MB).",
                400,
            )

        restored_name = file.filename
        if restored_name.lower().endswith(".huf"):
            restored_name = restored_name[:-4]
        if not restored_name:
            restored_name = "restored_file"

        dst_path = os.path.join(tmp_dir, "restored.output")

        try:
            stdout, stderr, _code = run_huffman(["", "3", src_path, dst_path, ""])
        except RuntimeError as exc:
            return _error_response(tmp_dir, str(exc), 503)

        err = _first_error(stdout) or _first_error(stderr)
        if err:
            return _error_response(tmp_dir, err, 500, log=(stdout + stderr)[-1500:])

        if not os.path.exists(dst_path):
            return _error_response(
                tmp_dir,
                "Decompression finished but no output file was produced. "
                "Is this really a .huf file created by this app?",
                500,
                log=stdout[-1500:],
            )

        result = parse_decompression_result(stdout)
        result["restoredFilename"] = restored_name

        response = send_file(
            dst_path,
            as_attachment=True,
            download_name=restored_name,
            mimetype="application/octet-stream",
        )
        response.headers["X-Stats"] = json.dumps(result)
        response.call_on_close(lambda: shutil.rmtree(tmp_dir, ignore_errors=True))
        return response
    except Exception as exc:  # noqa: BLE001
        return _error_response(tmp_dir, f"Unexpected server error: {exc}", 500)


@app.errorhandler(413)
def too_large(_exc):
    return jsonify(error="File too large for this demo server."), 413


@app.errorhandler(404)
def not_found(_exc):
    return jsonify(error="Not found."), 404


@app.errorhandler(500)
def server_error(_exc):
    return jsonify(error="Internal server error."), 500


if __name__ == "__main__":
    if not EXECUTABLE:
        print(
            "\n[WARNING] huffman_project executable was not found next to "
            "app.py.\n           Build it first: `make` (see README.md)\n"
        )
    # threaded=True so a slow compression doesn't block e.g. the health
    # check the frontend polls on load.
    app.run(port=5000, debug=False, threaded=True)