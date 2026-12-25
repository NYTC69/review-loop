"""For tests that run the coordinator source of an earlier release: the sibling modules that release imported and this
checkout no longer ships, loaded from the same revision. Test support only; the product imports none of this."""
import subprocess
import sys
import types
from pathlib import Path

FOLDER = Path(__file__).resolve().parent
RETIRED = ('evidence_guard', 'author_write_guard')


def sources(revision):
    """{module name: source} at that revision, for the retired modules it had."""
    found = {}
    for name in RETIRED:
        shown = subprocess.run(['git', 'show', f'{revision}:paired_session/{name}.py'], cwd=FOLDER,
                               capture_output=True, text=True, encoding='utf-8')
        if shown.returncode == 0:
            found[name] = shown.stdout
    return found


def modules(found):
    """Execute the sources; the result maps both import spellings, for `patch.dict(sys.modules, ...)`."""
    loaded = {}
    for name, source in found.items():
        module = types.ModuleType(name)
        module.__file__ = str(FOLDER / (name + '.py'))
        sys.modules[name] = module   # a dataclass looks its own module up while the source runs
        try:
            exec(compile(source, module.__file__, 'exec'), module.__dict__)
        finally:
            del sys.modules[name]
        loaded[name] = loaded['paired_session.' + name] = module
    return loaded
