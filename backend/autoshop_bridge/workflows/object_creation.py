"""Receipt-bound object creation; the injected adapter owns all IDE effects.

AutoShop, never this workflow, creates native containers and registration.
There is no implicit retry, rollback, compilation or project switching.
"""
import copy
import json
import re
from pathlib import Path, PureWindowsPath

from autoshop_bridge.errors import BridgeError, ConflictError
from autoshop_bridge.formats.st import validate_program_edit
from autoshop_bridge.formats.tables import addition, identifier
from autoshop_bridge.projects.identifiers import require_new_identifier, precheck_addition_names
from autoshop_bridge.storage import sha256

PROFILE = 'autoshop-ui-object-creation-v1'
NATIVE_OBJECTS = {
    'litest_fb': ('function_block', '.fb'),
    'litest_fc': ('function', '.fc'),
    'ld_fb': ('function_block', '.fb'),
    'structure': ('structure', '.stru'),
    'gvt': ('global_variables', '.gvt'),
    'litest_st': ('st_program', '.st'),
    'ld_subprogram': ('ladder_program', '.ld'),
}
KINDS = tuple(NATIVE_OBJECTS)
INITIAL_FIELDS = {'structure': {'members'}, 'litest_st': {'source'},
                  'litest_fb': {'source'}, 'litest_fc': {'source'}, 'ld_subprogram': set(), 'ld_fb': set(), 'gvt': set()}
LADDER_KINDS = frozenset(('ld_subprogram', 'ld_fb'))


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False).encode('ascii'))


def object_name(name, existing_names=()):
    require_new_identifier(name, existing_names=existing_names)
    precheck_addition_names(dict(operations=[dict(op='add', name=name)]))
    reserved = {'CON','PRN','AUX','NUL'} | {prefix+str(i) for prefix in ('COM','LPT') for i in range(1,10)}
    if name.upper() in reserved:
        raise BridgeError('Object name is a reserved Windows file name.')


def st_dialog_name(name):
    reserved = {'MAIN', 'CON', 'PRN', 'AUX', 'NUL'}
    reserved.update('{}{}'.format(prefix, n) for prefix in ('COM', 'LPT') for n in range(1, 10))
    if (not isinstance(name, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,58}', name)
            or not identifier(name) or name.upper() in reserved):
        raise BridgeError('ST dialog name must be 1..59 ASCII identifier characters; reserved names are blocked.')
    return 'SBR_' + name


def actual_name(kind, name):
    if kind == 'ld_subprogram':
        from autoshop_bridge.projects.litest_registration import subprogram_name
        return subprogram_name(name)
    return st_dialog_name(name) if kind == 'litest_st' else name


def initial_content(kind, source, members):
    if kind == 'gvt':
        if source is not None or members is not None:
            raise BridgeError('Global table creation takes only an exact name.')
        return {}
    if kind in LADDER_KINDS:
        if source is not None or members is not None:
            raise BridgeError('Blank LD creation takes no initial source or members.')
        return {}
    if kind in ('litest_fb', 'litest_st'):
        if members is not None or not isinstance(source, str) or not source.strip():
            raise BridgeError('LiteST creation requires nonempty source and no members.')
        validate_program_edit(source.encode('utf-8'))
        return dict(source=source)
    if kind == 'litest_fc':
        if members is not None or (source is not None and not isinstance(source, str)):
            raise BridgeError('LiteST FC creation accepts only optional source.')
        source = '' if source is None else source
        validate_program_edit(source.encode('utf-8'))
        return dict(source=source)
    if kind != 'structure' or source is not None or not isinstance(members, list) or not 1 <= len(members) <= 32:
        raise BridgeError('Structure creation requires 1..32 initial scalar members and no source.')
    names = []
    for row in members:
        if not isinstance(row, dict) or set(row) != {'name', 'data_type', 'comment'}:
            raise BridgeError('Initial members require name, data_type and comment.')
        require_new_identifier(row['name'], existing_names=names)
        precheck_addition_names(dict(operations=[dict(op='add', name=row['name'])]))
        addition(dict(op='add', **row), 'stru')
        names.append(row['name'])
    return dict(members=copy.deepcopy(members))


def validate_plan(plan):
    keys = {'schema', 'profile', 'kind', 'name', 'initial', 'baseline', 'save_project', 'plan_sha256'}
    if not isinstance(plan, dict) or set(plan) != keys or plan['schema'] != 1 or plan['profile'] != PROFILE:
        raise BridgeError('Unsupported object creation plan.')
    if plan['kind'] not in KINDS:
        raise BridgeError('Unsupported creation kind.')
    if type(plan['save_project']) is not bool:
        raise BridgeError('save_project must be an explicit boolean.')
    object_name(plan['name'])
    actual_name(plan['kind'], plan['name'])
    initial = plan['initial']
    if not isinstance(initial, dict) or set(initial) != INITIAL_FIELDS[plan['kind']]:
        raise BridgeError('Unexpected initial-content fields.')
    initial_content(plan['kind'], initial.get('source'), initial.get('members'))
    unsigned = {k: v for k, v in plan.items() if k != 'plan_sha256'}
    if digest(unsigned) != plan['plan_sha256']:
        raise ConflictError('Object creation plan was changed; prepare a new plan.')
    _clean(plan['baseline'])


def _clean(snapshot):
    required = {'project', 'identity', 'native_hashes', 'registration_sha256', 'object_names',
                'dirty_documents', 'dialogs', 'cell_edits'}
    extended = required | {'project_registration_baseline', 'mirror_sha256'}
    if not isinstance(snapshot, dict) or set(snapshot) not in (required, extended):
        raise BridgeError('Incomplete object-creation baseline.')
    if 'project_registration_baseline' in snapshot:
        from autoshop_bridge.projects.registration_baseline import load
        receipt = load(snapshot['project_registration_baseline'])
        if receipt['project_file'] != str(Path(snapshot['project']) / Path(receipt['project_file']).name):
            raise BridgeError('Creation plan project registration baseline belongs to a different project.')
        if receipt['closed_identity'] != snapshot['identity']:
            raise BridgeError('Creation plan registration process identity differs.')
    if any(snapshot[k] for k in ('dirty_documents', 'dialogs', 'cell_edits')):
        raise BridgeError('Creation requires a clean project with no dialogs or active cell edits.')
    if not isinstance(snapshot['native_hashes'], dict) or not isinstance(snapshot['object_names'], list):
        raise BridgeError('Invalid native/registration baseline.')
    identity = snapshot['identity']
    if (not isinstance(snapshot['project'],str) or not (Path(snapshot['project']).is_absolute() or PureWindowsPath(snapshot['project']).is_absolute())
            or not isinstance(identity,dict) or type(identity.get('pid')) is not int or identity['pid'] <= 0
            or not isinstance(snapshot['registration_sha256'],str) or not re.fullmatch('[0-9a-f]{64}',snapshot['registration_sha256'])
            or any(not isinstance(v,str) or not v for v in snapshot['object_names'])):
        raise BridgeError('Invalid absolute project/process/registration identity.')
    for name, value in snapshot['native_hashes'].items():
        if (not isinstance(name,str) or not name or Path(name).is_absolute() or PureWindowsPath(name).is_absolute()
                or PureWindowsPath(name).drive or '..' in PureWindowsPath(name).parts
                or not isinstance(value,str) or not re.fullmatch('[0-9a-f]{64}',value)):
            raise BridgeError('Invalid relative native path/hash baseline.')


class ObjectCreationWorkflow:
    """A consumed create call cannot be replayed, even when its outcome is unknown."""
    def __init__(self, backend):
        self.backend = backend
        self.attempted = False

    def prepare(self, kind, name, *, source=None, members=None, save_project=False):
        if kind not in KINDS:
            raise BridgeError('Supported creation kinds are LiteST or LD FB, LiteST or LD subprogram, structure and GVT.')
        object_name(name)
        actual_name(kind, name)
        content = initial_content(kind, source, members)
        if type(save_project) is not bool:
            raise BridgeError('save_project must be an explicit boolean.')
        baseline = self.backend.snapshot()
        _clean(baseline)
        self._available(baseline, kind, name)
        plan = dict(schema=1, profile=PROFILE, kind=kind, name=name,
                    initial=content, save_project=save_project, baseline=copy.deepcopy(baseline))
        plan['plan_sha256'] = digest(plan)
        return dict(status='object_creation_ready', plan=plan, created=False, saved=False,
                    compile_outcome='not_run')

    @staticmethod
    def _available(snapshot, kind, name):
        names = snapshot['object_names'] + [Path(p).stem for p in snapshot['native_hashes']]
        object_name(name, existing_names=names)
        saved = actual_name(kind, name)
        if saved != name:
            object_name(saved, existing_names=names)

    def create(self, plan, *, experimental=False):
        if not experimental:
            raise BridgeError('Object creation requires explicit experimental=True.')
        if self.attempted:
            raise ConflictError('Creation receipt consumed; inspect current state before any new plan.')
        validate_plan(plan)
        baseline = self.backend.snapshot()
        _clean(baseline)
        self._available(baseline, plan['kind'], plan['name'])
        if baseline != plan['baseline']:
            raise ConflictError('Project baseline changed after creation planning.')
        self.attempted = True
        stage = 'backup'
        backup = None
        submitted = False
        observed = None
        try:
            backup = self.backend.backup(plan)
            if not isinstance(backup, dict) or backup.get('verified') is not True or backup.get('unique') is not True:
                raise BridgeError('Verified non-overwriting creation backup required.')
            if self.backend.snapshot() != baseline:
                raise ConflictError('Project changed during creation backup.')
            stage = 'dialog_open'
            self.backend.open_dialog(plan['kind'])
            stage = 'dialog_configure'
            self.backend.configure_dialog(plan['kind'], plan['name'])
            self.backend.guard_before_submit(plan)
            stage = 'creation_submit'
            submitted = True
            self.backend.record(backup, dict(stage=stage, dispatch_may_have_occurred=True))
            self.backend.submit_dialog()
            stage = 'created_readback'
            observed = self.backend.observe(plan)
            if observed.get('created') is not True:
                raise BridgeError('Creation submission did not produce a uniquely identified native object.')
            self.backend.record(backup, dict(stage=stage, observed=observed))
            stage = 'initialize_and_save'
            self.backend.initialize(plan, observed, backup)
            save_result = None
            if plan['save_project']:
                stage = 'project_registration_save'
                save_result = self.backend.save_project(plan, backup)
            stage = 'final_readback'
            observed = self.backend.observe(plan)
            self.backend.verify_existing(plan)
            editor_proof = 'editor_tab_verified' if plan['kind'] in LADDER_KINDS else 'editor_readback_verified'
            required = ('created', 'saved', 'native_readback_verified', editor_proof)
            if any(observed.get(key) is not True for key in required):
                raise BridgeError('New object save/native/editor verification incomplete.')
            registered = observed.get('registration_verified') is True
            result = dict(status='object_created_saved' if registered else 'object_created_pending_registration',
                          kind=plan['kind'], requested_name=plan['name'], object=observed,
                          backup=backup, compile_outcome='not_run', requires_user_compile=True,
                          requires_user_project_save=not registered, project_atomic=False)
            if save_result is not None:
                result['save_evidence'] = save_result
            source = observed.get('registration_source') or {}
            if not registered and source.get('kind') == 'closed_hcp_live_tree_verified':
                result.update(requires_user_project_save=not plan['save_project'],
                              requires_project_registration_refresh=True,
                              registration_verification='close_and_capture_direct_hcp; do_not_repeat_creation_or_save')
            self.backend.record(backup, dict(stage='completed', result=result))
            return result
        except Exception as exc:
            # Read-only observation may itself fail; never infer absence from it.
            observation_error = None
            if submitted:
                try:
                    observed = self.backend.observe(plan)
                except Exception as read_error:
                    observation_error = str(read_error)
            result = dict(status='blocked', error_code='object_creation_partial_unknown' if submitted else 'object_creation_stopped',
                          stage=stage, error=str(exc), creation_dispatch_attempted=submitted,
                          target_may_have_changed=submitted, object=observed, observation_error=observation_error,
                          dialog_may_have_changed=stage != 'backup',
                          backup=backup, automatic_retry=False, automatic_rollback=False,
                          compile_outcome='not_run')
            if backup:
                try:
                    self.backend.record(backup, dict(stage='failed', result=result))
                except Exception as journal_error:
                    result['journal_error'] = str(journal_error)
            return result
