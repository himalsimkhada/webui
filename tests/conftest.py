"""Fixtures shared by the test modules: the `client` fixture from test_app."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_app import client  # noqa: E402,F401
