# -*- coding: utf-8 -*-
"""WIP TRACKER - the starter (2.8.0).  THE FILE THAT IS BUILT INTO THE EXE.

The exe is built once.  After that the program is updated by pasting its
.py files into the folder  code  next to "WIP TRACKER.exe":

    WIP TRACKER\\
        WIP TRACKER.exe
        _internal\\          the libraries and the built-in program
        code\\               <- the new .py files go here

At each start the files in  code  are checked (wip_version.py lists them),
copied to this computer and run from there.  So a program that is open does
not lock the folder, a shared drive is read once per update, and a half
pasted update is never run.  With no files there, the built-in program runs.

When an update cannot be used the person is told why, and the last version
that worked here (or the built-in one) opens instead.

Only the standard library is used here: this file must work even when the
pasted code does not.
"""
import ast
import hashlib
import importlib.util
import os
import re
import shutil
import sys
import traceback

# What this exe can run.  Raised, together with NEEDS_EXE in wip_version.py,
# when an update needs a new library: the old exe then says so.
EXE_LEVEL = 1
CODE_FOLDER = "code"
KEEP = 3                              # versions kept on this computer
TITLE = "WIP TRACKER"


def _never_called():
    """PyInstaller reads the imports of a file to know what to pack.  The
    program itself (the built-in copy), and parts of Python and Qt an update
    may want later although nothing uses them today."""
    import qt_app  # noqa
    import argparse, array, asyncio, base64, binascii, bisect, bz2, calendar, cmath, codecs  # noqa
    import collections, collections.abc, colorsys, concurrent.futures, configparser, contextlib  # noqa
    import copy, csv, ctypes, ctypes.wintypes, dataclasses, datetime, decimal, difflib  # noqa
    import email, email.mime.multipart, email.mime.text, enum, errno, filecmp, fnmatch  # noqa
    import fractions, functools, gc, getpass, glob, gzip, hashlib, heapq, hmac, html  # noqa
    import html.parser, http.client, importlib.metadata, importlib.resources, inspect, io  # noqa
    import itertools, json, linecache, locale, logging, logging.handlers, lzma, math  # noqa
    import mimetypes, multiprocessing, numbers, operator, pathlib, pickle, platform, pprint  # noqa
    import queue, random, sched, secrets, select, shelve, shlex, signal, smtplib, socket  # noqa
    import sqlite3, ssl, stat, statistics, string, struct, subprocess, tarfile, tempfile  # noqa
    import textwrap, threading, time, timeit, types, typing, unicodedata, urllib.parse  # noqa
    import urllib.request, uuid, warnings, weakref, xml.dom.minidom, xml.etree.ElementTree  # noqa
    import xml.sax, zipfile, zlib, zoneinfo  # noqa
    import PySide6.QtCore, PySide6.QtGui, PySide6.QtWidgets, PySide6.QtSvg  # noqa
    import PySide6.QtPrintSupport, PySide6.QtNetwork  # noqa


# ---------------------------------------------------------------------
#  folders
# ---------------------------------------------------------------------
def program_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def local_dir():
    """Where the checked copies live on this computer."""
    env = os.environ.get("WIP_CODE_DIR")
    if env:
        return env
    home = os.path.expanduser("~")
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
    elif sys.platform == "darwin":
        base = os.path.join(home, "Library", "Application Support")
    else:
        base = os.path.join(home, ".local", "share")
    return os.path.join(base, "WIP TRACKER", "program")


def tell(text, ask=False):
    """A plain Windows message (Qt is not loaded yet).  ask: Yes / No."""
    if os.name == "nt":
        try:
            import ctypes
            r = ctypes.windll.user32.MessageBoxW(None, text, TITLE, 0x40000 | (0x24 if ask else 0x30))
            return r == 6
        except Exception:
            pass
    try:
        sys.stderr.write(text + "\n")
    except Exception:
        pass
    return True


# ---------------------------------------------------------------------
#  reading an update
# ---------------------------------------------------------------------
def stamp(data):
    """A file's fingerprint; Windows or Unix line ends are the same."""
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()[:16]


def version_info(data):
    """VERSION, NEEDS_EXE and FILES out of wip_version.py, read as text:
    nothing of it is run."""
    out = {}
    for node in ast.parse(data.decode("utf-8-sig")).body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            try:
                out[node.targets[0].id] = ast.literal_eval(node.value)
            except ValueError:
                pass
    if not out.get("VERSION") or not isinstance(out.get("FILES"), dict):
        raise ValueError("wip_version.py is not complete")
    return out


def number(version):
    return tuple(int(x) for x in re.findall(r"\d+", str(version))[:4])


def find_code(folder):
    """The folder that holds the files: `code` itself, or the one folder
    in it (a downloaded zip pasted with its own folder)."""
    if not os.path.isdir(folder):
        return None
    if any(n.lower().endswith(".py") for n in os.listdir(folder)):
        return folder
    subs = [os.path.join(folder, n) for n in sorted(os.listdir(folder))]
    subs = [d for d in subs if os.path.isfile(os.path.join(d, "wip_version.py"))]
    return subs[0] if len(subs) == 1 else None


class Problem(Exception):
    """An update that cannot be used; the text is for the person."""


def read_update(folder):
    """{"version", "id", "files": {name: bytes}} of a complete update, or
    None when the folder holds none.  Problem: it is there but not usable."""
    src = find_code(folder)
    if src is None:
        return None
    try:
        with open(os.path.join(src, "wip_version.py"), "rb") as f:
            vdata = f.read()
        info = version_info(vdata)
    except FileNotFoundError:
        raise Problem("The file wip_version.py is missing in the code folder.")
    except (OSError, ValueError, SyntaxError) as e:
        raise Problem("The file wip_version.py in the code folder cannot be read (%s)." % e)
    if int(info.get("NEEDS_EXE", 1)) > EXE_LEVEL:
        raise Problem("Version %s needs a newly built program (a new library came with it).\n\n"
                      "Build the exe again from the same files." % info["VERSION"])
    files, missing, other = {"wip_version.py": vdata}, [], []
    for name, want in sorted(info["FILES"].items()):
        if os.path.basename(name) != name:
            raise Problem("The file wip_version.py in the code folder is damaged.")
        try:
            with open(os.path.join(src, name), "rb") as f:
                data = f.read()
        except OSError:
            missing.append(name)
            continue
        if stamp(data) != want:
            other.append(name)
        files[name] = data
    if missing or other:
        text = "The files of version %s in the code folder are not complete." % info["VERSION"]
        if missing:
            text += "\n\nMissing:\n   " + "\n   ".join(missing)
        if other:
            text += "\n\nFrom another version, or changed:\n   " + "\n   ".join(other)
        raise Problem(text + "\n\nPaste all the .py files of the version again.")
    h = hashlib.sha256()
    for name in sorted(files):
        h.update(name.encode("utf-8") + b"\0" + stamp(files[name]).encode("ascii") + b"\n")
    return {"version": info["VERSION"], "id": h.hexdigest()[:16], "files": files}


# ---------------------------------------------------------------------
#  the copies on this computer:  program\2.8.1_ab12...\
#     _ok    it has opened here      _tried   a start of it has not finished
# ---------------------------------------------------------------------
def mark(d, name, on=True):
    p = os.path.join(d, name)
    try:
        if on:
            with open(p, "w") as f:
                f.write("1")
        elif os.path.exists(p):
            os.remove(p)
    except OSError:
        pass


def has(d, name):
    return os.path.exists(os.path.join(d, name))


def install(up):
    """The update as a folder on this computer (made once)."""
    root = local_dir()
    d = os.path.join(root, "%s_%s" % (re.sub(r"[^0-9A-Za-z.]", "", up["version"]), up["id"]))
    if os.path.isdir(d):
        if all(_same(os.path.join(d, n), data) for n, data in up["files"].items()):
            return d
        shutil.rmtree(d, ignore_errors=True)
    for name, data in up["files"].items():
        try:
            compile(data, name, "exec", dont_inherit=True)
        except (SyntaxError, ValueError) as e:
            raise Problem("The file %s in the code folder has an error:\n%s" % (name, e))
    tmp = "%s.tmp%d" % (d, os.getpid())
    try:
        os.makedirs(tmp)
        for name, data in up["files"].items():
            with open(os.path.join(tmp, name), "wb") as f:
                f.write(data)
        try:
            os.rename(tmp, d)
        except OSError:
            if not os.path.isdir(d):          # else: two programs opened at once
                raise
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return d


def _same(path, data):
    try:
        with open(path, "rb") as f:
            return f.read() == data
    except OSError:
        return False


def copies():
    """The versions that have opened on this computer, the last used first."""
    root = local_dir()
    out = []
    try:
        for n in os.listdir(root):
            d = os.path.join(root, n)
            if ".tmp" not in n and has(d, "_ok"):
                out.append((os.path.getmtime(os.path.join(d, "_ok")), d))
    except OSError:
        pass
    return [d for _t, d in sorted(out, reverse=True)]


def tidy(keep):
    for d in [x for x in copies() if x != keep][KEEP - 1:]:
        shutil.rmtree(d, ignore_errors=True)


def version_of(d):
    return os.path.basename(d).split("_")[0]


# ---------------------------------------------------------------------
#  running
# ---------------------------------------------------------------------
class CodeFinder:
    """The program's own modules come from this folder, before the built-in
    ones.  Everything else (Qt, openpyxl...) is found as always."""

    def __init__(self, folder):
        self.folder = folder
        self.names = {n[:-3] for n in os.listdir(folder) if n.endswith(".py")}

    def find_spec(self, name, path=None, target=None):
        if name in self.names:
            return importlib.util.spec_from_file_location(
                name, os.path.join(self.folder, name + ".py"))
        return None


def built_in_version():
    try:
        import wip_version
        return wip_version.VERSION
    except Exception:
        return "0"
    finally:
        sys.modules.pop("wip_version", None)


def choose(program=None, built=None):
    """The folder to run, or None for the built-in program."""
    built = built_in_version() if built is None else built
    program = program or program_dir()
    code = os.path.join(program, CODE_FOLDER)
    try:
        os.makedirs(code, exist_ok=True)
    except OSError:
        pass
    try:
        up = read_update(code)
        if up is None:
            return None
        d = install(up)
    except Problem as e:
        why = str(e)
    except OSError as e:
        why = "The code folder could not be copied to this computer.\n\n%s" % e
    else:
        if number(up["version"]) < number(built):
            if not has(d, "_older"):
                mark(d, "_older")
                tell("The code folder holds version %s, the program itself is %s.\n\n"
                     "The newer one is opened.  The files in the code folder can be "
                     "deleted." % (up["version"], built))
            return None
        if has(d, "_tried") and not has(d, "_ok"):
            back = last_good(built, d)
            if not tell("The last start of version %s did not finish.\n\n"
                        "Yes: try it again\nNo: open version %s"
                        % (up["version"], version_of(back) if back else built), ask=True):
                return back
        return d
    back = last_good(built)
    tell(why + "\n\nVersion %s is opened instead." % (version_of(back) if back else built))
    return back


def last_good(built, but=None):
    for d in copies():
        if d != but and number(version_of(d)) >= number(built):
            return d
    return None


def start(folder):
    """Imports the program from the folder (None: built-in) and gives its
    qt_app module."""
    sys.meta_path[:] = [f for f in sys.meta_path if not isinstance(f, CodeFinder)]
    if folder:
        finder = CodeFinder(folder)
        for n in finder.names:
            sys.modules.pop(n, None)
        sys.dont_write_bytecode = False       # compiled once, then read fast
        sys.meta_path.insert(0, finder)
        mark(folder, "_tried")

        def opened():
            mark(folder, "_ok")
            mark(folder, "_tried", False)
            tidy(folder)
        sys.wip_opened = opened               # qt_app calls it once its window is up
    else:
        sys.wip_opened = None
    import qt_app
    return qt_app


def main():
    folder = choose()
    try:
        app = start(folder)
    except Exception as e:
        if folder is None:
            raise
        traceback.print_exc()
        version = version_of(folder)
        mark(folder, "_ok", False)
        names = CodeFinder(folder).names
        back = last_good(built_in_version(), folder)
        for n in names:
            sys.modules.pop(n, None)
        tell("Version %s could not be opened:\n\n%s: %s\n\nVersion %s is opened instead."
             % (version, type(e).__name__, e, version_of(back) if back else built_in_version()))
        app = start(back)
    return app.main()


if __name__ == "__main__":
    sys.exit(main())
