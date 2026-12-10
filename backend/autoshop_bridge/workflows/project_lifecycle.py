"""Explicit, task-scoped lifecycle calls through the application CLI."""

from datetime import datetime, timezone
import json
from pathlib import Path
import re

from autoshop_bridge import storage
from autoshop_bridge.errors import BridgeError, FormatRejection
from autoshop_bridge.projects.offline_guard import exclusive_hcp
from autoshop_bridge.windows import project_lifecycle as window


_ACTIONS = {'open': {'open'}, 'close': {'close'}, 'reopen': {'close', 'open'}}
_FIELDS = {'schema', 'project_file', 'pid', 'process_creation_time', 'actions', 'task', 'expires_at'}


def _authorization_error(message):
    return FormatRejection(message, code='project_lifecycle_authorization_rejected')


def _read_authorization(path, expected, project, pid, action):
    if path is None or not re.fullmatch(r'[0-9a-f]{64}', expected or ''):
        raise _authorization_error('Provide an explicit authorization file and its SHA-256.')
    try:
        target = window._path(path)
        if project.parent in target.parents or not target.is_file() or target.stat().st_nlink != 1:
            raise _authorization_error('Use a regular authorization file outside the project.')
        with target.open('rb') as stream:
            raw = stream.read(8193)
    except (OSError, BridgeError) as exc:
        if isinstance(exc, FormatRejection):
            raise
        raise _authorization_error('The authorization file is missing or unavailable.') from exc
    if len(raw) > 8192 or storage.sha256(raw) != expected:
        raise _authorization_error('The authorization file changed or is too large.')
    try:
        scope = json.loads(raw.decode('utf-8-sig'))
        expires = datetime.fromisoformat(scope['expires_at'].replace('Z', '+00:00'))
        target = Path(scope['project_file'])
    except (ValueError, AttributeError, TypeError, KeyError) as exc:
        raise _authorization_error('Invalid authorization document.') from exc
    if (set(scope) != _FIELDS or type(scope['schema']) is not int or scope['schema'] != 1
            or target != project or type(scope['pid']) is not int or scope['pid'] != pid
            or type(scope['process_creation_time']) is not int or scope['process_creation_time'] <= 0
            or not isinstance(scope['task'], str) or not scope['task'].strip()):
        raise _authorization_error('Authorization does not bind this project, process and task.')
    allowed = scope['actions']
    if (not isinstance(allowed, list) or any(item not in ('open', 'close') for item in allowed)
            or not _ACTIONS[action].issubset(allowed)):
        raise _authorization_error('The requested action is outside the authorized scope.')
    if expires.utcoffset() is None or expires <= datetime.now(timezone.utc):
        raise _authorization_error('Authorization has expired or its timestamp lacks an offset.')
    return scope


def execute(action, *, project, pid, expect_snapshot_sha256, output, authorization_file=None,
            expect_authorization_sha256=None, timeout=15):
    if action not in _ACTIONS or type(pid) is not int or not 0 < pid <= 0xFFFFFFFF:
        raise BridgeError('Use an explicit lifecycle action and positive Windows PID.')
    hcp = window.project_path(project)
    _read_authorization(authorization_file, expect_authorization_sha256, hcp, pid, action)
    driver = window.WindowsProjectDriver(hcp, pid)

    def authorize(operation, identity):
        scope = _read_authorization(authorization_file, expect_authorization_sha256, hcp, pid, operation)
        if (identity['pid'], identity['creation_time']) != (pid, scope['process_creation_time']):
            raise _authorization_error('The AutoShop process was replaced after authorization.')
        if operation == 'open':
            with exclusive_hcp(hcp):
                pass

    result = None
    try:
        with storage.target_lock(hcp):
            evidence = window.FileEvidence(hcp, output)
            receipt = dict(project_file=str(hcp), pid=pid, action=action,
                           authorization_sha256=expect_authorization_sha256, output=str(evidence.output))
            evidence.log('authorization-scope', receipt)
            try:
                result = window.run(driver, action, expect_snapshot_sha256, evidence,
                                    experimental=True, timeout=timeout, authorize=authorize)
            except window.LifecycleError as exc:
                result = exc.result
                if getattr(exc.__cause__, 'code', None):
                    result['error_code'] = exc.__cause__.code
            result = {**receipt, **result}
    except (BridgeError, OSError) as exc:
        if result is None:
            raise
        return dict(result, status='project_lifecycle_cleanup_failed', cleanup_error=str(exc),
                    requires_inspection_before_retry=True)
    return result
