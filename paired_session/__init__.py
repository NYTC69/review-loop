"""paired-session coordinator."""
import os
import sys

# A test never reads the operator profiles of the machine it runs on; its child processes inherit this.
if 'unittest' in sys.modules or 'pytest' in sys.modules:
    os.environ.setdefault('PAIRED_SESSION_INTERNAL_TEST_OPERATOR_DIR',
                          os.path.join(os.path.dirname(os.path.abspath(__file__)), 'no-operator-folder-under-test'))
