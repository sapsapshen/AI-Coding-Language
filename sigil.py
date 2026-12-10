#!/usr/bin/env python3
"""Launcher for the Sigil compiler MVP: python sigil.py <command> ..."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from sigilc.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
