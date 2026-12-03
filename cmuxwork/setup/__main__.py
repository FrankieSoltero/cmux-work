"""`python -m cmuxwork.setup`: run the setup wizard and exit with its code."""
import sys

from cmuxwork.setup.wizard import main

sys.exit(main())
