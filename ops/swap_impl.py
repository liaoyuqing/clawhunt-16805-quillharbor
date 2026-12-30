"""Swap environment/api/quill between the reference and starter trees."""
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIVE = os.path.join(ROOT, "environment", "api", "quill")
SRC = {"ref": os.path.join(ROOT, "solution", "reference-src", "quill"),
       "starter": os.path.join(ROOT, "solution", "starter-src", "quill")}


def main():
    which = sys.argv[1] if len(sys.argv) > 1 else "ref"
    src = SRC[which]
    for name in os.listdir(LIVE):
        path = os.path.join(LIVE, name)
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
        elif name.endswith(".py"):
            os.remove(path)
    for name in os.listdir(src):
        if name.endswith(".py"):
            shutil.copy2(os.path.join(src, name), os.path.join(LIVE, name))
    print("swapped to", which, len(os.listdir(LIVE)), "files")


if __name__ == "__main__":
    main()
