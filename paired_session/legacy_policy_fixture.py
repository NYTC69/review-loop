"""Create a saved v3.21 policy fixture using the current offline harness."""
from contextlib import contextmanager
from pathlib import Path
import sys
from unittest.mock import patch

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from paired_session import coordinator


@contextmanager
def saved_legacy_policy(module=coordinator):
    original = module.Coordinator._config

    def legacy_config(self, saved=None):
        config = original(self, saved=saved)
        for key in ('review_policy', 'usage_context', 'usage_context_source'):
            config.pop(key, None)
        return config

    with patch.object(module.Coordinator, '_config', legacy_config):
        yield


if __name__ == '__main__':
    with saved_legacy_policy():
        raise SystemExit(coordinator.main())
