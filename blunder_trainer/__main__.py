"""Lets the package run as `python -m blunder_trainer`."""

import sys

from .cli import main

sys.exit(main())
