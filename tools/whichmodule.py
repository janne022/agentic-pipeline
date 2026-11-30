"""Print WHICH diffsource.py a test run actually imports.

A "mutation survived" result is only evidence if you know which file pytest
loaded. A `cp -a`'d tree whose `.venv` points at another clone reports green
for a file nobody edited, which is how a red mutation reads as a pass.

Three facts, all printed:

* the imported module's `__file__` — the file an edit has to land in;
* `sys.prefix` and the venv's `pyvenv.cfg` — the interpreter belongs to THIS
  tree, not to another clone;
* whether that module is byte-identical to this tree's `src/` copy — if not,
  the tests are not running the code in this working tree at all.

Run from the repository root, with that tree's own interpreter:

    .venv/bin/python tools/whichmodule.py
"""

import sys
from pathlib import Path

import agentic_pipeline.diffsource as module

tree = Path(__file__).resolve().parent.parent
module_path = Path(module.__file__).resolve()
local_src = (tree / "src" / "agentic_pipeline" / "diffsource.py").resolve()
pyvenv = Path(sys.prefix) / "pyvenv.cfg"

print("module :", module_path)
print("prefix :", Path(sys.prefix).resolve())
print("pyvenv :", pyvenv.read_text(encoding="utf-8").splitlines()[0]
      if pyvenv.exists() else "<missing>")
print("local src        :", local_src)
print("imported==src    :", module_path == local_src)

source = module_path.read_text(encoding="utf-8")
print("call-site exclude present:", "exclude=_self_refs(repo)" in source)
