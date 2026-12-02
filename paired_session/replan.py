"""Re-plan a parked work item on an isolated view of a moved Git base."""
import copy
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat
import subprocess
import tempfile

try:
    from paired_session import candidate_tree
except ModuleNotFoundError:
    import candidate_tree


def git(repo, *args, data=None, index=None):
    env = {**candidate_tree.git_env(), 'GIT_LITERAL_PATHSPECS': '1'}
    if args[0] == 'fetch':  # the caller supplies an absolute local workspace
        env['GIT_ALLOW_PROTOCOL'] = 'file'
    if index is not None:
        env['GIT_INDEX_FILE'] = str(index)
    command = candidate_tree.git_command(*args, cwd=repo)
    if args[0] == 'apply':
        # Git can crash applying a deletion with an empty attribute source. Plain worktree application
        # needs no attribute source. The command still disables hooks, filters and external diff drivers.
        command = [part for part in command if not part.startswith('--attr-source=')]
    result = subprocess.run(command, cwd=repo, env=env,
                            input=data, capture_output=True, timeout=600)
    if result.returncode:
        raise ValueError(f'replan git {args[0]} (exit {result.returncode}): ' + result.stderr.decode(errors='replace').strip()[-600:])
    return result.stdout


def names(data):
    return {os.fsdecode(path) for path in data.split(b'\0') if path}


def changed(repo, base):
    return names(git(repo, 'diff', '--no-renames', '--name-only', '-z', base, '--')) | names(
        git(repo, 'ls-files', '--others', '--exclude-standard', '-z')) | names(
        git(repo, 'diff', '--cached', '--no-renames', '--name-only', '-z', base, '--'))


def tree(repo, base, paths):
    """Write a Git tree through a private index. Never stage the owner's work."""
    with tempfile.TemporaryDirectory() as tmp:
        index = Path(tmp) / 'index'
        git(repo, 'read-tree', base, index=index)
        entries = bytearray()
        modes = candidate_tree.windows_git_modes(repo) if os.name == 'nt' else {}
        # Apply exact file entries. A path becoming a directory never selects its unlisted children.
        for name in sorted(paths):
            path = repo / name
            if any(parent.is_symlink() for parent in path.parents if repo in parent.parents):
                present = False
            else:
                present = path.is_symlink() or (os.path.lexists(path) and not path.is_dir())
            if not present:
                git(repo, 'update-index', '--force-remove', '--', name, index=index)
                continue
            if path.is_symlink():
                mode, data = '120000', os.fsencode(os.readlink(path))
            elif path.is_file():
                mode = modes.get(name, '100644') if os.name == 'nt' else (
                    '100755' if path.stat().st_mode & stat.S_IXUSR else '100644')
                data = path.read_bytes()
            else:
                raise ValueError('cannot deliver this file type: ' + name)
            oid = git(repo, 'hash-object', '-w', '--no-filters', '--stdin', data=data).strip()
            entries.extend(mode.encode() + b' ' + oid + b'\t' + os.fsencode(name) + b'\0')
        if entries:
            git(repo, 'update-index', '-z', '--index-info', data=bytes(entries), index=index)
        return git(repo, 'write-tree', index=index).decode().strip()


def patch(repo, before, after, paths=()):
    return git(repo, 'diff', '--binary', '--full-index', '--no-renames', '--no-ext-diff',
               '--no-textconv', before, after, '--', *paths)


def outstanding_findings(old, archive):
    by_origin = {}
    # A successor can already have a parent blocker called F001 and a distinct local F001.
    for row in (*old.get('item_blockers', []), *old.get('replan_pending_findings', []), *old['finding_ledger']):
        key = (row.get('origin_run', str(archive)), row.get('origin_id', row['id']))
        by_origin[key] = row
    active, used = [], set()
    next_id = max([old['next_finding_id'], *(int(row['id'][1:]) + 1 for row in by_origin.values())])
    for (origin, origin_id), row in by_origin.items():
        if row.get('status') not in ('open', 'awaiting-revalidation'):
            continue
        item = {**copy.deepcopy(row), 'origin_run': origin, 'origin_id': origin_id, 'status': 'open'}
        if item['id'] in used:
            item['id'] = f'F{next_id:03d}'
            next_id += 1
        used.add(item['id'])
        active.append(item)
    return active, next_id


def path_list(paths):
    valid = set()
    for name in paths:
        path = PurePosixPath(name)
        if (not path.parts or path.is_absolute() or path.as_posix() != name or '\\' in name
                or any(part == '..' or part.lower() == '.git' for part in path.parts)):
            raise ValueError('--include-path needs a literal repository-relative file name')
        valid.add(name)
    return valid


def prepare(source, private, base, selected, manifest, snapshot_file):
    chosen = path_list(selected)
    dirty = changed(source, base)
    if unknown := chosen - dirty:
        raise ValueError('--include-path is not a changed file: ' + ', '.join(sorted(unknown)))
    for name in chosen:
        path = source / name
        if (path.is_dir() and not path.is_symlink()) or any(p.is_symlink() for p in path.parents if source in p.parents):
            raise ValueError('--include-path needs an individual file reached without a symlink parent: ' + name)
    imported = tree(source, base, chosen)
    private.mkdir(mode=0o700)
    git(private, 'init', '-q')
    for key in ('user.name', 'user.email'):
        value = subprocess.run(candidate_tree.git_command('config', '--get', key, cwd=source),
                               cwd=source, env=candidate_tree.git_env(), capture_output=True, timeout=60)
        if value.returncode == 0:
            git(private, 'config', '--local', key, os.fsdecode(value.stdout).rstrip('\n'))
    git(private, 'fetch', '--quiet', '--no-tags', str(source), base)
    git(private, 'checkout', '--quiet', '--detach', base)
    delta = patch(source, base, imported)
    if delta:
        git(private, 'apply', '--binary', '--whitespace=nowarn', '-', data=delta)
    if tree(private, base, chosen) != imported:
        raise ValueError('the isolated replan workspace differs from the selected files')
    baseline = json.dumps({'initial': {p: v for p, v in manifest if v != 'missing'},
                           'index': git(source, 'ls-files', '-s', '-z').hex()}).encode()
    snapshot_file.write_bytes(baseline)
    return {'source': str(source), 'private': str(private), 'base': base, 'imported': imported,
            'selected': sorted(chosen), 'excluded': sorted(dirty - chosen),
            'snapshot': str(snapshot_file), 'sha256': hashlib.sha256(baseline).hexdigest(),
            'ref': git(source, 'rev-parse', '--symbolic-full-name', 'HEAD').decode().strip()}


def load_baseline(binding):
    data = Path(binding['snapshot']).read_bytes()
    if hashlib.sha256(data).hexdigest() != binding['sha256']:
        raise ValueError('the replan baseline changed')
    return json.loads(data)



def stage_entries(raw):
    return {os.fsdecode(row.partition(b'\t')[2]): row for row in raw.split(b'\0') if row}


def validate_delivery(binding, initial, final_paths, live, final, *, other_dirty=(), replay=False):
    """Block collisions with retained work, including a new owner edit during the run."""
    def parents(paths):
        return {str(parent) for name in paths for parent in PurePosixPath(name).parents}
    protected = set(binding['excluded']).union(other_dirty)
    candidates = set(final_paths)
    retained = (candidates & protected) | (parents(candidates) & protected) | (candidates & parents(protected))
    if retained:
        raise ValueError('the plan changed a file retained by the operator: ' + ', '.join(sorted(retained)))
    for path in final_paths:
        allowed = [initial.get(path)]
        if replay:
            allowed.append(final.get(path))
        if live.get(path) not in allowed:
            raise ValueError('operator file changed since replan: ' + path)


def check_source(binding, snap, extra=()):
    source, private = Path(binding['source']), Path(binding['private'])
    base = binding['base']
    if (git(source, 'rev-parse', 'HEAD').decode().strip() != base
            or git(source, 'rev-parse', '--symbolic-full-name', 'HEAD').decode().strip() != binding['ref']):
        raise ValueError('operator HEAD or branch changed since replan')
    paths = changed(private, base) | set(binding['selected']) | set(extra)
    current = {path: value for path, value in snap(source)[1] if value != 'missing'}
    baseline = load_baseline(binding)
    validate_delivery(binding, baseline['initial'], paths, current, {}, other_dirty=changed(source, base) - paths)
    initial = stage_entries(bytes.fromhex(baseline['index']))
    index = stage_entries(git(source, 'ls-files', '-s', '-z'))
    for path in paths:
        if initial.get(path) != index.get(path):
            raise ValueError('operator index changed since replan: ' + path)


def deliver(binding, delivery, evidence, snap, write_json):
    """Publish exactly the reviewed delta, retaining unrelated working files and index entries."""
    source, private = Path(binding['source']), Path(binding['private'])
    base, commit = binding['base'], delivery.get('commit')
    journal = evidence / 'replan-delivery.json'
    replay = journal.exists()
    record = json.loads(journal.read_text()) if replay else None
    head = git(source, 'rev-parse', 'HEAD').decode().strip()
    if (head != base and not (replay and commit and head == commit)
            or git(source, 'rev-parse', '--symbolic-full-name', 'HEAD').decode().strip() != binding['ref']):
        raise ValueError('operator HEAD or branch changed since replan')
    paths = sorted(changed(private, base) | set(binding['selected']))
    live, final = ({p: v for p, v in snap(repo)[1] if v != 'missing'} for repo in (source, private))
    baseline = load_baseline(binding)
    validate_delivery(binding, baseline['initial'], paths, live, final, other_dirty=changed(source, base) - set(paths), replay=replay)
    before_index = stage_entries(bytes.fromhex(baseline['index']))
    now_index = stage_entries(git(source, 'ls-files', '-s', '-z'))
    final_index = stage_entries(git(private, 'ls-files', '-s', '-z')) if commit else {}
    for path in paths:
        if now_index.get(path) != before_index.get(path) and not (replay and commit and now_index.get(path) == final_index.get(path)):
            raise ValueError('operator index changed since replan: ' + path)
    target = tree(private, base, paths)
    delta = patch(private, binding['imported'], target)
    receipt = {'base': base, 'commit': commit, 'tree': target, 'paths': paths, 'patch_sha256': hashlib.sha256(delta).hexdigest()}
    if replay and record != receipt:
        raise ValueError('scoped delivery differs from its journal')
    pending = [p for p in paths if live.get(p) != final.get(p)]
    remaining = patch(private, binding['imported'], target, pending) if pending else b''
    if remaining:
        git(source, 'apply', '--check', '--binary', '-', data=remaining)
    if not replay:
        write_json(journal, receipt)
    if remaining:
        git(source, 'apply', '--binary', '--whitespace=nowarn', '-', data=remaining)
    if commit:
        git(source, 'fetch', '--quiet', '--no-tags', '--no-write-fetch-head', str(private), commit)
        if head == base:
            git(source, 'update-ref', *(['--no-deref'] if binding['ref'] == 'HEAD' else []), binding['ref'], commit, base)
        if paths:
            # Index-info names exact entries, including removals. A pathspec reset would also stage descendants.
            remove = b'0 ' + b'0' * len(commit) + b'\t'
            records = [remove + os.fsencode(path) for path in paths if path not in final_index]
            records.extend(final_index[path] for path in paths if path in final_index)
            git(source, 'update-index', '-z', '--index-info', data=b'\0'.join(records) + b'\0')
    return paths


# Only coordinator-owned active outputs move. The lease, progress stream, detached-process
# records, user files and the immutable generation archives stay at their public paths.
OUTPUTS = ('context', 'internal', 'evidence', 'rounds', 'backlog.md', 'delivery-report.md',
           'findings-ledger.json', 'findings-ledger.md', 'open-findings.md', 'plan-reduced.md',
           'plan.md', 'review-comparison.md', 'review-report.md', 'scope-change-report.md',
           'usage.json', 'usage.md')


def activate(run_dir, generation, old_names, new_names, write_json):
    archive = generation / 'prior'
    for name in old_names:
        if not os.path.lexists(archive / name):
            (run_dir / name).rename(archive / name)
    for name in new_names:
        staged = generation / 'prepared' / name
        if staged.exists():
            staged.rename(run_dir / name)
    write_json(run_dir / 'state.json', json.loads((generation / 'next-state.json').read_text()))
    (run_dir / 'replan-pending.json').unlink()
