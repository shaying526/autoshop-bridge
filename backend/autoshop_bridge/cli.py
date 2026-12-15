"""JSON command-line interface; errors go to stderr with a nonzero status."""

import argparse
import json
import sys
from pathlib import Path

from autoshop_bridge import __version__
from autoshop_bridge import service
from autoshop_bridge.errors import BridgeError
from autoshop_bridge.workflows.source import LITERAL_REGIONS


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        prog="autoshop_bridge",
        description="AutoShop ST / ST-backed FB / FC source bridge (experimental write-back).",
    )
    root.add_argument("--version", action="version", version=__version__)
    commands = root.add_subparsers(dest="command", required=True)
    cmd = commands.add_parser(
        "ladder-network-plan",
        help="Preflight LD FB and standalone LD network operations",
        description="Prepare a ladder network plan. Restore uses file mode with the whole project closed. "
                    "V4.12 replace_embedded_st supports standalone LD and registered LD FBs in file mode, and ordinary LD subprograms "
                    "or LD FBs in editor mode, including observed first-rung blocks in multi-EXECUTE diagrams. "
                    "V4.12 set_contact and set_operand support either mode for LD programs and LD FBs. "
                    "V4.12 insert_mc_rung inserts MC_Power, MC_ReadActualPosition or MC_MoveAbsolute into an empty LD network in file mode. "
                    "V4.12 insert_network adds a titled empty network around an observed LD or LD FB network, including paired EXECUTE relocation. "
                    "Tail insertion supports observed coil, two-branch ordinary coil, CALL, project FB and EXECUTE rungs. New editor tail layouts require --save. "
                    "V4.12 set_network_title changes an existing LD program or LD FB title in either mode. "
                    "For diagrams with EXECUTE, editor mode verifies the original title in the native dialog and requires --save. "
                    "V4.12 delete removes a range of observed empty or comment-only networks in either mode. "
                    "Set include_logic: true for observed 6.2 execution networks and first or last ranges. "
                    "Deletion affecting EXECUTE in a registered LD subprogram or LD FB also verifies HCP. "
                    "V4.12 move_network and copy_network reuse a whole network within one 6.2 LD diagram. "
                    "Mixed parallel networks include the reviewed common contact after a merge or a serial contact within one branch. "
                    "With source_program, copy_network also copies supported empty, series, two-branch ordinary coil or single-contact EXECUTE networks between registered objects. "
                    "Mixed parallel copies between registered objects preserve both the branch connections and the series contact. "
                    "A three-branch ordinary coil network can be copied between registered objects in either mode. "
                    "Use source_project with an absolute HCP path for an independent closed source project. "
                    "An optional operand_map applies exact operand substitutions in the target diagram. EXECUTE source text is preserved. "
                    "A configured project FB call can be copied with target_instance and named pin bindings derived from the source network. "
                    "Editor mode supports observed empty, series and two-branch ordinary coil networks with explicit --save. "
                    "move_network preserves EXECUTE references. File mode can cross supported EXECUTE networks. "
                    "Editor mode crosses supported empty or series networks. "
                    "copy_network also supports a normally open contact driving a single first-rung EXECUTE in a registered LD subprogram or LD FB, with a separate HCP reference. "
                    "Moving or copying an ordinary network across EXECUTE in a registered LD subprogram or LD FB also verifies HCP. "
                    "V4.12 insert_execute fills an empty LD subprogram or LD FB network in either mode. Editor registration is confirmed after normal closure. "
                    "restore_execute_insert, restore_execute_delete, restore_execute_insert_network, restore_execute_network_reuse, restore_execute_parallel_contacts, restore_execute_tonr, restore_execute_timer, restore_execute_word, restore_execute_comparison and restore_execute_series_comparison restore the corresponding file-mode diagram and HCP pair. "
                    "V4.12 insert_coil_rung inserts an ordinary, SET or RST coil with one contact or up to three mixed "
                    "contacts in series in MAIN.LD, ordinary LD subprograms or LD FBs, in file or editor mode. "
                    "An ordinary coil also supports two parallel contacts. Both layouts accept rising_edge and falling_edge. "
                    "File mode also supports three parallel contacts feeding an ordinary coil in an empty 6.2 LD program or LD FB network with sufficient drawing rows. "
                    "V4.12 set_parallel_contacts adds or removes the last parallel contact of an ordinary coil rung with one to three contacts in either mode and can make room by shifting qualified following networks. "
                    "Supply the coil and ordered expected and value contact lists. "
                    "V4.12 insert_tonr_rung inserts an M contact and a TONR with named PT, R, Q and ET operands in an empty network. "
                    "set_tonr_pin changes one named operand on an observed TONR record. Both support file and editor mode. "
                    "V4.12 insert_timer_rung and set_timer_pin take explicit instruction TPR, TONR, TOFR or TACR and support the same four named pins, file mode and editor mode. "
                    "V4.12 insert_word_rung and set_word_operand support MOV, MOVP, DMOV and DMOVP with source and destination, "
                    "INC, INCP, DINC, DINCP, DEC and DDEC with target, and ADD, DADD, SUB, DSUB, MUL, DMUL, DIV and DDIV "
                    "with left, right and destination. "
                    "insert_word_rung accepts contact_type and an optional serial comparison with instruction, left and right. "
                    "Editor mode requires --save. "
                    "V4.12 insert_comparison_rung inserts an LD or LDD comparison and an M coil in an empty network. "
                    "set_comparison_operand changes one operand at an exact comparison contact. Both support file and editor mode. "
                    "V4.12 insert_series_comparison inserts a comparison before an identified element in an existing serial rung. "
                    "It preserves the original contacts, ordinary coil and remaining networks in both modes. "
                    "V4.12 insert_series_contact inserts a normally open, normally closed or edge contact before an identified "
                    "element of an existing serial rung in file or editor mode. "
                    "The series contact commands also add or remove one ordinary single-column contact between a verified "
                    "two- or three-branch merge and ordinary coil. This editor case requires explicit --save. "
                    "They can also add or remove a single-column ordinary contact inside one observed two- or three-branch "
                    "rung. Other branches keep their logic. This editor case requires explicit --save. "
                    "V4.12 delete_series_contact removes one identified ordinary, edge or comparison contact from a verified "
                    "serial rung in file or editor mode, with at least one contact remaining. "
                    "Use set_contact or set_operand for an existing edge contact. "
                    "V4.12 insert_project_call supports either mode for observed interfaces with global instances in MAIN or ordinary LD, "
                    "and a one-input, one-output LiteST FB with an existing local VAR instance inside an Easy522 LD FB. "
                    "V4.12 set_project_call_pin edits a named operand on a configured project FB call in file or editor mode, "
                    "including the Easy522 LD FB local call above. "
                    "V4.12 add_project_call_input binds one new BOOL input on an existing one-input LiteST FB call in closed MAIN or ordinary LD. "
                    "V4.12 MAIN.LD append_call, insert_call and set_call_target support either mode for a registered ordinary LD or LiteST subprogram.",
    )
    cmd.add_argument("--mode", required=True, choices=("file", "editor"))
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--program", required=True)
    cmd.add_argument("--changes", dest="changes_file", required=True, type=Path)
    cmd.add_argument("--output", required=True, type=Path)
    cmd.add_argument("--pid", type=int)
    cmd.add_argument("--registration-baseline", dest="registration", type=Path)
    cmd = commands.add_parser("ladder-network-apply", help="Apply a reviewed ladder network plan")
    cmd.add_argument("--plan-file", required=True, type=Path)
    cmd.add_argument("--expect-plan-sha256", dest="expected_plan_sha256", required=True)
    cmd.add_argument("--backup-root", required=True, type=Path)
    cmd.add_argument("--experimental", action="store_true")
    cmd.add_argument("--save", action="store_true", help="Explicitly save the verified editor buffer")
    cmd.add_argument("--buffer-receipt", type=Path, help="New external receipt for a separate editor save")
    cmd = commands.add_parser("ladder-network-editor-save", help="Explicitly save and verify a previously checked LD buffer")
    cmd.add_argument("--receipt-file", required=True, type=Path)
    cmd.add_argument("--expect-receipt-sha256", dest="expected_receipt_sha256", required=True)
    cmd.add_argument("--experimental", action="store_true")
    cmd = commands.add_parser("ladder-network-execute-confirm", help="Verify saved editor EXECUTE registration changes after normal closure")
    cmd.add_argument("--receipt-file", required=True, type=Path)
    cmd.add_argument("--expect-receipt-sha256", dest="expected_receipt_sha256", required=True)
    cmd = commands.add_parser("ladder-editor-diff", help="Compare active LD graphics or materialized embedded ST with disk")
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--program", required=True, help="Exact name of the active registered ladder diagram")
    cmd.add_argument("--pid", required=True, type=int)
    cmd.add_argument("--registration-baseline", required=True, dest="registration", type=Path)
    cmd.add_argument("--offset", type=int, default=0)
    cmd.add_argument("--limit", type=int, default=50)
    cmd.add_argument("--output", type=Path, help="New complete JSON difference report outside the project")
    cmd = commands.add_parser("gvt-device-read", help="Read a saved Easy522 GVT D, M, X or Y binding and its extent")
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--table", required=True, help="Exact registered GVT filename, including .gvt")
    cmd.add_argument("--name", dest="names", action="append", required=True, help="Exact root variable name (repeatable)")
    cmd = commands.add_parser("gvt-device-plan", help="Preview an Easy522 GVT D, M, X or Y binding and address conflicts")
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--table", required=True, help="Exact registered GVT filename, including .gvt")
    cmd.add_argument("--mode", required=True, choices=("file", "editor"))
    cmd.add_argument("--changes", dest="changes_file", required=True, type=Path, help="JSON changes with name, expected and value")
    cmd.add_argument("--output", required=True, type=Path, help="New plan file outside the project")
    cmd.add_argument("--pid", type=int, help="Exact AutoShop process for editor mode")
    cmd.add_argument("--registration-baseline", dest="registration", type=Path, help="Closed registration baseline for editor mode")
    cmd = commands.add_parser("gvt-device-apply", help="Apply a verified GVT root binding and read back the saved native table")
    cmd.add_argument("--plan-file", required=True, type=Path)
    cmd.add_argument("--expect-plan-sha256", required=True)
    cmd.add_argument("--backup-root", required=True, type=Path)
    cmd.add_argument("--experimental", action="store_true")
    cmd.add_argument("--save", action="store_true", help="Required for editor mode to save the verified buffer")
    cmd = commands.add_parser("structure-rename-plan", help="Plan member renames and associated metadata; source references are left to the caller")
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--changes", required=True, dest="changes_file", type=Path)
    cmd.add_argument("--workspace", required=True, type=Path)
    cmd = commands.add_parser("structure-rename-apply", help="Apply a reviewed member rename plan with full backups and readback")
    cmd.add_argument("--plan-file", required=True, type=Path)
    cmd.add_argument("--expect-plan-sha256", required=True, dest="expected_plan_sha256")
    cmd.add_argument("--backup-root", required=True, type=Path)
    cmd.add_argument("--experimental", action="store_true")
    cmd = commands.add_parser("declarations-read", help="Read declaration identities and definitions without ST source")
    cmd.add_argument("native", type=Path)
    cmd.add_argument("--output", type=Path)
    cmd = commands.add_parser("declarations-review", help="Export a declaration review CSV from an offline workspace")
    cmd.add_argument("--workspace", required=True, type=Path)
    cmd.add_argument("--file", dest="files", action="append", default=[], help="Exact registered filename, repeatable")
    cmd.add_argument("--output", required=True, type=Path)
    cmd = commands.add_parser("declarations-review-check", help="Qualify selected CSV proposals and export offline changes")
    cmd.add_argument("--workspace", required=True, type=Path)
    cmd.add_argument("--csv", dest="csv_file", required=True, type=Path)
    cmd.add_argument("--output", required=True, type=Path)
    cmd = commands.add_parser("instances-editor-initial-read", help="Read actual displayed instance member initial values")
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--table", required=True)
    cmd.add_argument("--instance", required=True)
    cmd.add_argument("--physical-select", action="store_true",
                     help="Move the real mouse pointer and single-click the exact instance row before reading or editing initial values; explicit opt-in")
    cmd.add_argument("--member-path", dest="member_paths", action="append",
                     help="Explicit relative structure/FB member path to expose; repeat for multiple paths")
    cmd.add_argument("--pid", type=int)
    cmd.add_argument("--open", dest="open_if_missing", action="store_true")
    cmd.add_argument("--output", type=Path)
    cmd = commands.add_parser("editor-declarations-delete", help="Explicit experimental declaration deletion through AutoShop",
                              description="Use --kind fb for LiteST or qualified LD FB declarations. "
                                          "Use --kind fbi for a qualified global FB instance table.")
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--object", required=True, dest="program")
    cmd.add_argument("--kind", required=True, choices=("fb", "fc", "stru", "gvt", "fbi"))
    cmd.add_argument("--changes", required=True, type=Path)
    cmd.add_argument("--expect-sha256", required=True, dest="expected_sha256")
    cmd.add_argument("--pid", type=int)
    cmd.add_argument("--open", dest="open_if_missing", action="store_true")
    cmd.add_argument("--save", action="store_true")
    cmd.add_argument("--backup-root", type=Path)
    cmd.add_argument("--experimental", action="store_true")
    cmd.add_argument("--dry-run", action="store_true")
    cmd = commands.add_parser("offline-export", help="Freeze direct-HCP project baseline into an external workspace")
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--workspace", required=True, type=Path)
    cmd.add_argument("--system-definitions-dir", type=Path, help="Freeze installed XML type definitions for named system inputs")
    cmd = commands.add_parser("offline-fb-plan", help="Preflight creation of a LiteST FB in a closed project")
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--name", required=True)
    cmd.add_argument("--comment", default="", help="One line of plain comment text; omit for a blank FB")
    cmd.add_argument("--output", required=True, type=Path)
    cmd = commands.add_parser("offline-st-plan", help="Preflight a LiteST subprogram in a closed AutoShop V4.12.0.3 project")
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--name", required=True, help="Subprogram name suffix; AutoShop uses the SBR_ prefix")
    cmd.add_argument("--source-file", type=Path, help="UTF-8 initial body; omit to create a blank subprogram")
    cmd.add_argument("--output", required=True, type=Path)
    cmd = commands.add_parser("offline-ld-plan", help="Preflight a new LD subprogram in a closed V4.12.0.3 project")
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--name", required=True, help="Subprogram name suffix; AutoShop uses the SBR_ prefix")
    cmd.add_argument("--execute-source-file", type=Path, help="UTF-8 ST body for the first network's EXECUTE block")
    cmd.add_argument("--execute-contact", help="Normally open EXECUTE condition; defaults to M8000")
    cmd.add_argument("--output", required=True, type=Path)
    cmd = commands.add_parser("offline-ld-fb-plan", help="Preflight a blank LD FB in a closed AutoShop V4.12.0.3 project")
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--name", required=True, help="Exact new FB name")
    cmd.add_argument("--output", required=True, type=Path)
    cmd = commands.add_parser("offline-fc-plan", help="Preflight a LiteST FC in a closed AutoShop V4.12.0.3 project")
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--name", required=True, help="Exact new FC name")
    cmd.add_argument("--source-file", type=Path, help="UTF-8 initial body; omit to create a blank FC")
    cmd.add_argument("--output", required=True, type=Path)
    cmd = commands.add_parser("offline-stru-plan", help="Preflight a structure in a closed AutoShop V4.12.0.3 project")
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--name", required=True, help="New structure name")
    cmd.add_argument("--members-file", required=True, type=Path, help="UTF-8 JSON list of initial members")
    cmd.add_argument("--output", required=True, type=Path)
    cmd = commands.add_parser('offline-gvt-plan', help='Preflight an empty named global variable table in a closed V4.12.0.3 project')
    cmd.add_argument('--project', required=True, type=Path)
    cmd.add_argument('--name', required=True)
    cmd.add_argument('--output', required=True, type=Path)
    for kind in ("fb", "st", "ld", "ld-fb", "fc", "stru", "gvt"):
        cmd = commands.add_parser("offline-{}-create".format(kind), help="Apply a reviewed closed-project creation plan")
        cmd.add_argument("--plan-file", required=True, type=Path)
        cmd.add_argument("--expect-plan-sha256", dest="expected_plan_sha256", required=True)
        cmd.add_argument("--backup-root", required=True, type=Path)
        cmd.add_argument("--experimental", action="store_true")
    cmd = commands.add_parser("offline-import-plan", help="Plan importing registered FBs, structures and ordinary subprograms between closed projects")
    cmd.add_argument("--source", required=True, type=Path)
    cmd.add_argument("--target", required=True, type=Path)
    cmd.add_argument("--object", dest="objects", action="append", required=True, help="Exact registered object name; repeat for multiple objects")
    cmd.add_argument("--system-definitions-dir", type=Path, help="Installed XML directory for vendor structure dependencies")
    cmd.add_argument("--output", required=True, type=Path)
    cmd = commands.add_parser("offline-import-apply", help="Apply a reviewed object import to a closed target project")
    cmd.add_argument("--plan-file", required=True, type=Path)
    cmd.add_argument("--expect-plan-sha256", required=True)
    cmd.add_argument("--backup-root", required=True, type=Path)
    cmd.add_argument("--experimental", action="store_true")
    cmd = commands.add_parser('offline-copy-plan', help='Plan registered copies or named module groups in a closed target')
    cmd.add_argument('--project', required=True, type=Path)
    cmd.add_argument('--source-project', type=Path,
                     help='Separate closed source for object-only module groups. Unmapped symbols remain shared by name.')
    selection = cmd.add_mutually_exclusive_group(required=True)
    selection.add_argument('--copy', dest='copies', action='append', help='Exact source=destination; repeat as needed')
    selection.add_argument('--module-groups', type=Path, help='JSON groups of object, global variable and FB instance copies')
    cmd.add_argument('--output', required=True, type=Path)
    cmd = commands.add_parser('offline-copy-apply', help='Create and register reviewed object copies in one closed project')
    cmd.add_argument('--plan-file', required=True, type=Path)
    cmd.add_argument('--expect-plan-sha256', required=True)
    cmd.add_argument('--backup-root', required=True, type=Path)
    cmd.add_argument('--experimental', action='store_true')
    cmd = commands.add_parser('offline-program-plan', help='Plan an ordinary program rename or deletion in a closed project')
    cmd.add_argument('--project', required=True, type=Path)
    cmd.add_argument('--action', required=True, choices=('rename', 'delete'))
    cmd.add_argument('--object', required=True, dest='selection', help='Exact registered caption, alias or file name')
    cmd.add_argument('--new-name', help='New full SBR_ name for a LiteST rename')
    cmd.add_argument('--output', required=True, type=Path)
    cmd = commands.add_parser('offline-program-apply', help='Apply a reviewed ordinary program rename or deletion')
    cmd.add_argument('--plan-file', required=True, type=Path)
    cmd.add_argument('--expect-plan-sha256', required=True)
    cmd.add_argument('--backup-root', required=True, type=Path)
    cmd.add_argument('--experimental', action='store_true')
    cmd = commands.add_parser('editor-program-plan', help='Review an ordinary program rename or deletion in AutoShop')
    cmd.add_argument('--project', required=True, type=Path)
    cmd.add_argument('--action', required=True, choices=('rename', 'delete'))
    cmd.add_argument('--object', required=True, dest='selection')
    cmd.add_argument('--new-name')
    cmd.add_argument('--output', required=True, type=Path)
    cmd.add_argument('--project-registration-baseline', required=True, dest='registration_baseline', type=Path)
    cmd.add_argument('--pid', type=int)
    cmd = commands.add_parser('editor-program-apply', help='Apply and explicitly save one reviewed ordinary program tree change')
    cmd.add_argument('--plan-file', required=True, type=Path)
    cmd.add_argument('--expect-plan-sha256', required=True)
    cmd.add_argument('--backup-root', required=True, type=Path)
    cmd.add_argument('--project-registration-baseline', required=True, dest='registration_baseline', type=Path)
    cmd.add_argument('--pid', type=int)
    cmd.add_argument('--experimental', action='store_true')
    cmd = commands.add_parser('editor-program-verify', help='Verify a saved tree change after the project is closed')
    cmd.add_argument('--run-file', required=True, type=Path)
    cmd.add_argument('--expect-run-sha256', required=True)
    cmd.add_argument('--output', type=Path)
    cmd = commands.add_parser('program-folder-read', help='Read display folders and member order from a closed project')
    cmd.add_argument('--project', required=True, type=Path)
    cmd.add_argument('--category', choices=('program', 'fb', 'fc'), default='program')
    cmd = commands.add_parser('program-folder-plan', help='Plan a folder or member change in the AutoShop project tree')
    cmd.add_argument('--project', required=True, type=Path)
    cmd.add_argument('--category', choices=('program', 'fb', 'fc'), default='program')
    selection = cmd.add_mutually_exclusive_group(required=True)
    selection.add_argument('--create', metavar='FOLDER')
    selection.add_argument('--move', metavar='OBJECT')
    selection.add_argument('--rename-folder', metavar='PATH')
    selection.add_argument('--move-folder', metavar='PATH')
    selection.add_argument('--delete-folder', metavar='EMPTY_PATH')
    cmd.add_argument('--new-name', help='New leaf name for --rename-folder')
    cmd.add_argument('--to', dest='destination', default='/', help='Exact folder path, with / for the program root')
    cmd.add_argument('--output', required=True, type=Path)
    cmd.add_argument('--project-registration-baseline', dest='registration_baseline', type=Path)
    cmd.add_argument('--pid', type=int)
    cmd = commands.add_parser('program-folder-apply', help='Update the reviewed folder.txt of a closed project')
    cmd.add_argument('--plan-file', required=True, type=Path)
    cmd.add_argument('--expect-plan-sha256', required=True)
    cmd.add_argument('--backup-root', required=True, type=Path)
    cmd.add_argument('--experimental', action='store_true')
    cmd = commands.add_parser('editor-program-folder-apply', help='Apply a reviewed folder change in AutoShop and save')
    cmd.add_argument('--plan-file', required=True, type=Path)
    cmd.add_argument('--expect-plan-sha256', required=True)
    cmd.add_argument('--backup-root', required=True, type=Path)
    cmd.add_argument('--project-registration-baseline', required=True, dest='registration_baseline', type=Path)
    cmd.add_argument('--pid', type=int)
    cmd.add_argument('--experimental', action='store_true')
    cmd = commands.add_parser('editor-program-folder-verify', help='Verify a saved program folder change after normal closure')
    cmd.add_argument('--run-file', required=True, type=Path)
    cmd.add_argument('--expect-run-sha256', required=True)
    cmd.add_argument('--output', type=Path)
    for name in ("offline-check", "offline-build"):
        cmd = commands.add_parser(name, help="Qualify existing registered offline targets" if name.endswith("check") else "Build hash-bound offline project candidates")
        cmd.add_argument("--workspace", required=True, type=Path)
        cmd.add_argument("--changes", required=True, type=Path,
                         help="Target list. Use source_file or inline source_patch (source-patch schema 1/2/3) per ST, FB or FC body.")
    cmd = commands.add_parser("offline-apply", help="Apply an exact offline plan while holding exclusive HCP access")
    cmd.add_argument("--plan-file", required=True, type=Path)
    cmd.add_argument("--expect-plan-sha256", dest="expected_plan_sha256", required=True)
    cmd.add_argument("--backup-root", required=True, type=Path)
    cmd.add_argument("--experimental", action="store_true")
    cmd = commands.add_parser("offline-restore", help="Explicitly restore a retained offline batch after fresh backups")
    cmd.add_argument("--receipt-file", required=True, type=Path)
    cmd.add_argument("--expect-receipt-sha256", dest="expected_receipt_sha256", required=True)
    cmd.add_argument("--backup-root", required=True, type=Path)
    cmd.add_argument("--experimental", action="store_true")
    cmd = commands.add_parser("system-variables-read", help="Read vendor system definitions for registered system tables")
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--definitions-dir", required=True, type=Path)
    cmd.add_argument("--table")
    cmd.add_argument("--type-name")
    cmd.add_argument("--search")
    cmd.add_argument("--limit", type=int, default=20)
    cmd.add_argument("--offset", type=int, default=0)
    cmd.add_argument("--output", type=Path)
    for family in ("modbus-rtu", "axis-settings"):
        for action in ("read", "plan", "apply"):
            cmd = commands.add_parser(f"{family}-{action}", help=f"{action} closed Easy522 {family} configuration")
            if action != "apply":
                cmd.add_argument("--project", required=True, type=Path)
            if action == "plan":
                cmd.add_argument("--changes", required=True, type=Path)
                cmd.add_argument("--output", required=True, type=Path)
            elif action == "apply":
                cmd.add_argument("--plan-file", required=True, type=Path)
                cmd.add_argument("--expect-plan-sha256", required=True)
                cmd.add_argument("--backup-root", required=True, type=Path)
                cmd.add_argument("--experimental", action="store_true")
    cmd = commands.add_parser("axis-read", help="List observed EtherCAT axis names and direct LD MC axis references")
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--consumer", help="Exact registered LD filename, e.g. MAIN.LD")
    cmd = commands.add_parser("ethercat-pdo-read", help="Read configured EtherCAT TxPDO, generated variable and optional LD ST use")
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--axis", required=True, action="append", help="Exact axis name; repeat for multiple axes")
    cmd.add_argument("--pdo", default="6061:00", help="Hexadecimal index:subindex")
    cmd.add_argument("--consumer", help="Exact registered LD containing an optional embedded ST consumer")
    cmd = commands.add_parser("project-dependencies-read", help="Audit a closed project's ESI, library and type sources")
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--esi-dir", action="append", type=Path, help="Explicit ESI XML directory; repeat to compare catalogs")
    cmd.add_argument("--library-dir", action="append", type=Path, help="Explicit AutoShop library package directory")
    cmd.add_argument("--expect-library", action="append", help="Expected library package file-name version as Name=version")
    cmd.add_argument("--system-definitions-dir", type=Path, help="Explicit AutoShop system XML directory")
    cmd.add_argument("--type-name", action="append", help="Exact project, system or qualified library type; repeat as needed")
    cmd.add_argument("--explain-types", action="store_true", default=argparse.SUPPRESS,
                     help="Explain exact --type-name candidates, qualified library alternatives and pre-page pin filters")
    cmd.add_argument("--type-source", choices=("all", "project", "system", "library", "builtin"),
                     help="List declarations from this source, optionally narrowed by --type-name")
    cmd.add_argument("--pin-direction", choices=("IN", "OUT", "INOUT", "VAR", "MEMBER"),
                     help="Exact declaration category. MEMBER selects structure fields, VAR selects locals.")
    cmd.add_argument("--pin-name", help="Exact declaration name, case insensitive")
    cmd.add_argument("--default-raw", help="Exact native FB initializer text, including empty text. No inferred defaults.")
    cmd.add_argument("--type-limit", type=int, help="Declaration page size (1..200, default 20)")
    cmd.add_argument("--type-offset", type=int, help="Zero-based offset into matched declarations")
    cmd.add_argument("--pdo", default="6061:00", help="Hexadecimal PDO index:subindex used for the generated-table cross-check")
    cmd = commands.add_parser("modbus-tcp-read", help="Read Modbus TCP connections and mappings from a closed project")
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--connection", type=int, help="One-based connection ordinal")
    cmd.add_argument("--local", action="append", default=[],
                     help="Exact local operand, e.g. D33, MyRealArray[0] or Station.Command (repeatable)")
    cmd = commands.add_parser("modbus-tcp-review", help="Export a closed project's Modbus TCP review CSV and findings")
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--output", required=True, type=Path, help="New CSV file outside the project")
    cmd.add_argument("--connection", type=int, help="Filter the CSV to one original connection; review still covers the project")
    cmd.add_argument("--local", action="append", default=[], help="Filter CSV mappings by exact local operand (repeatable)")
    cmd.add_argument("--min-cycle-ms", type=int, help="Optionally flag configured rows whose cycle is below this threshold")
    cmd = commands.add_parser("gvt-rename-impact", help="Review code, Modbus TCP and watch references before a GVT root rename")
    cmd.add_argument("--project", type=Path, required=True, help="Closed project")
    cmd.add_argument("--table", required=True, help="Registered relative .gvt file name")
    cmd.add_argument("--name", required=True, help="Existing root name")
    cmd.add_argument("--limit", type=int, default=20, help="Code matches per page")
    cmd.add_argument("--offset", type=int, default=0, help="Offset in code matches")
    cmd = commands.add_parser("modbus-tcp-usage", help="Find GVT roots without observed Modbus TCP references in a closed project")
    cmd.add_argument("--project", required=True, type=Path)
    cmd = commands.add_parser("modbus-tcp-find", help="Look up GVT roots separately in explicitly listed closed projects")
    cmd.add_argument("--project", dest="projects", required=True, action="append", type=Path,
                     help="One HCP or its directory per option (repeatable, no recursive search)")
    cmd.add_argument("--name", dest="names", required=True, action="append",
                     help="Exact GVT root name, case-insensitive (repeatable)")
    cmd = commands.add_parser("modbus-tcp-estimate", help="Estimate offline serial polling demand per TCP endpoint and station")
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--response-ms", required=True, type=float, help="Assumed successful round trip in ms, including overhead")
    cmd.add_argument("--cycle-ms", type=int, help="Override all cyclic periods in ms, otherwise use configured positive periods")
    cmd.add_argument("--retries", type=int, help="Override retries after the initial attempt (0..15), otherwise use row limits")
    cmd = commands.add_parser("modbus-tcp-diff",
                              help="Compare Modbus TCP connections and show field changes for unique local operands")
    cmd.add_argument("--left", required=True, type=Path)
    cmd.add_argument("--right", required=True, type=Path)
    cmd.add_argument("--left-connection", type=int)
    cmd.add_argument("--right-connection", type=int)
    cmd.add_argument("--row-pair", action="append", default=[],
                     help="Compare LEFT_ROW=RIGHT_ROW using original one-based ordinals of the two explicit connections (repeatable)")
    cmd.add_argument("--local", action="append", default=[],
                     help="Exact local operand, e.g. D33, MyRealArray[0] or Station.Command (repeatable)")
    for name, description in (
        ("read", "Read the native mapping grid of a selected connection in an opened project"),
        ("edit", "Preview or explicitly save Modbus mapping row edits, insertions, deletions and moves in AutoShop"),
        ("connection-read", "Read a selected connection's IPv4, port, timeout and enable control in AutoShop"),
        ("connection-edit", "Preview or save Modbus TCP connection creation, deletion, rename or property edits in AutoShop"),
    ):
        cmd = commands.add_parser("modbus-tcp-editor-" + name, help=description)
        cmd.add_argument("--project", type=Path, required=True)
        cmd.add_argument("--pid", type=int, required=True)
        cmd.add_argument("--project-registration-baseline", dest="registration_file", type=Path, required=True)
        cmd.add_argument("--connection", type=int, required=name != "connection-edit")
        if name.endswith("edit"):
            changes_help = ("JSON row changes with set, add, delete or move_before"
                            if name == "edit" else "JSON connection change; omit --connection for add")
            cmd.add_argument("--changes", type=Path, required=True, help=changes_help)
            cmd.add_argument("--expect-sha256", dest="expected_sha256", required=True)
            mode = cmd.add_mutually_exclusive_group(required=True)
            mode.add_argument("--dry-run", action="store_true")
            mode.add_argument("--save", action="store_true")
            cmd.add_argument("--experimental", action="store_true")
            cmd.add_argument("--backup-root", type=Path)

    cmd = commands.add_parser("device-comments-read", help="Read saved direct device comments from a closed project")
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--address", dest="addresses", action="append", default=[], help="Exact device address (repeatable)")
    cmd = commands.add_parser("device-comments-plan", help="Preview adding, replacing or clearing device comments")
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--changes", required=True, type=Path, help="UTF-8 JSON with address, expected comment and replacement")
    cmd.add_argument("--output", required=True, type=Path, help="New plan file outside the project")
    cmd = commands.add_parser("device-comments-apply", help="Apply a verified device comment plan to a closed project")
    cmd.add_argument("--plan-file", required=True, type=Path)
    cmd.add_argument("--expect-plan-sha256", required=True)
    cmd.add_argument("--backup-root", required=True, type=Path, help="Backup directory outside the project")
    cmd.add_argument("--experimental", action="store_true")
    for name, description in (
        ("read", "Read specified addresses in an opened AutoShop device table"),
        ("edit", "Preview or explicitly save device comment edits in an opened AutoShop project"),
    ):
        cmd = commands.add_parser("device-comments-editor-" + name, help=description)
        cmd.add_argument("--project", required=True, type=Path)
        cmd.add_argument("--pid", required=True, type=int)
        cmd.add_argument("--project-registration-baseline", dest="registration_file", type=Path, required=True)
        cmd.add_argument("--open", dest="open_if_missing", action="store_true", help="Open the device table tab")
        if name == "read":
            cmd.add_argument("--address", dest="addresses", action="append", required=True, help="Exact address, repeatable")
        else:
            cmd.add_argument("--changes", type=Path, required=True, help="Same JSON operations as device-comments-plan")
            cmd.add_argument("--expect-sha256", dest="expected_sha256", required=True, help="Saved table hash from editor read")
            mode = cmd.add_mutually_exclusive_group(required=True)
            mode.add_argument("--dry-run", action="store_true")
            mode.add_argument("--save", action="store_true", help="Edit the native buffer and explicitly save after verification")
            cmd.add_argument("--backup-root", type=Path, help="Required for --save, outside the project")
            cmd.add_argument("--experimental", action="store_true")
    cmd = commands.add_parser("modbus-tcp-import-plan", help="Preview selected mapping rows for an existing or new target connection")
    cmd.add_argument("--source", required=True, type=Path)
    cmd.add_argument("--target", required=True, type=Path)
    cmd.add_argument("--source-connection", required=True, type=int, help="One-based source connection ordinal")
    destination = cmd.add_mutually_exclusive_group()
    destination.add_argument("--target-connection", type=int, help="One-based target ordinal; required without a unique exact endpoint match")
    destination.add_argument("--new-connection", type=Path,
                             help="JSON object with target name and IP, plus optional port, timeout_ms and enable_control")
    selection = cmd.add_mutually_exclusive_group(required=True)
    selection.add_argument("--row", dest="rows", action="append", type=int,
                           help="One-based source mapping row ordinal (repeatable)")
    selection.add_argument("--local", action="append",
                           help="Exact, unique source local operand such as D33 or Station.Command (repeatable)")
    cmd.add_argument("--target-local", dest="target_locals", action="append", metavar="SOURCE_ROW=OPERAND",
                     help="Change a selected row's target local operand to the same device area or symbol type (repeatable)")
    cmd.add_argument("--target-trigger", dest="target_triggers", action="append", metavar="SOURCE_ROW=OPERAND",
                     help="Set a selected event row's target trigger to a device bit, BOOL symbol, member, or array element (repeatable)")
    cmd.add_argument("--transform", type=Path, help="JSON station, station_map, remote_offset and/or local_offsets for selected rows")
    cmd.add_argument("--output", type=Path, help="New plan file outside the projects")
    cmd = commands.add_parser("modbus-tcp-import-batch-plan",
                              help="Preview one import across several explicitly paired Modbus TCP connections")
    cmd.add_argument("--source", required=True, type=Path)
    cmd.add_argument("--target", required=True, type=Path)
    cmd.add_argument("--selections", required=True, type=Path, help="JSON file containing explicit connection pairs and row selections")
    cmd.add_argument("--output", type=Path, help="New plan file outside the projects")
    cmd = commands.add_parser("modbus-tcp-import-apply", help="Apply a verified Modbus TCP mapping plan to a closed target")
    cmd.add_argument("--plan-file", required=True, type=Path)
    cmd.add_argument("--expect-plan-sha256", required=True)
    cmd.add_argument("--backup-root", required=True, type=Path, help="Backup directory outside both projects")
    cmd.add_argument("--experimental", action="store_true")
    cmd = commands.add_parser("modbus-tcp-edit-plan", help="Preview Modbus TCP mapping add, set, delete and reorder in a closed project")
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--connection", required=True, type=int, help="One-based connection ordinal")
    cmd.add_argument("--changes", required=True, type=Path, help="JSON changes using original row numbers and hashes")
    cmd.add_argument("--output", type=Path, help="New plan file outside the project")
    cmd = commands.add_parser("modbus-tcp-edit-apply", help="Apply a verified Modbus TCP edit plan to a closed project")
    cmd.add_argument("--plan-file", required=True, type=Path)
    cmd.add_argument("--expect-plan-sha256", required=True)
    cmd.add_argument("--backup-root", required=True, type=Path, help="Backup directory outside the project")
    cmd.add_argument("--experimental", action="store_true")
    cmd = commands.add_parser("modbus-tcp-connection-plan", help="Preview connection creation, property edits and deletion in a closed project")
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--changes", required=True, type=Path, help="JSON connection additions, edits and deletions")
    cmd.add_argument("--initialize-missing", action="store_true",
                     help="Start from empty only when the observed V4.12.0.3 project already registers a missing config")
    cmd.add_argument("--output", type=Path, help="New plan file outside the project")
    cmd = commands.add_parser("modbus-tcp-connection-apply", help="Apply a verified Modbus TCP connection plan")
    cmd.add_argument("--plan-file", required=True, type=Path)
    cmd.add_argument("--expect-plan-sha256", required=True)
    cmd.add_argument("--backup-root", required=True, type=Path, help="Backup directory outside the project")
    cmd.add_argument("--experimental", action="store_true")
    cmd = commands.add_parser("modbus-tcp-restore", help="Restore a verified Modbus TCP backup to its original closed project")
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--backup", required=True, type=Path, help="Original Modbus TCP backup directory")
    cmd.add_argument("--prior-backup", dest="prior_backups", action="append", type=Path,
                     help="Earlier adjacent Modbus TCP backup, repeat from newest to oldest")
    cmd.add_argument("--connection", type=int, help="Restore mappings only on this unchanged connection")
    cmd.add_argument("--row", dest="rows", type=int, action="append",
                     help="Restore a one-based mapping slot on --connection, repeat for multiple slots")
    cmd.add_argument("--row-pair", action="append", default=[], metavar="CURRENT=BACKUP",
                     help="Replace original current row with backup row, even after row counts changed (repeatable)")
    cmd.add_argument("--insert-row", action="append", default=[], metavar="BEFORE=BACKUP",
                     help="Insert before an original current row, or use end=BACKUP to append (repeatable)")
    cmd.add_argument("--expect-candidate-sha256", help="Pin the exact configuration digest returned by --preview")
    cmd.add_argument("--preview", action="store_true", help="Show each rollback and final changes without writing")
    cmd.add_argument("--expect-current-sha256", required=True)
    cmd.add_argument("--backup-root", type=Path, help="New backup directory outside the project, required for writes")
    cmd.add_argument("--experimental", action="store_true")
    cmd = commands.add_parser(
        "instances-editor-read", help="Read the global FB instance editor"
    )
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--table", required=True)
    cmd.add_argument("--pid", type=int)
    cmd.add_argument("--open", dest="open_if_missing", action="store_true")
    cmd.add_argument("--output", type=Path)
    for name, help_text in (
        ("instances-editor-add", "Add project FB instances using IDE defaults"),
        ("instances-editor-edit", "Edit existing FBI fields with complete native readback"),
    ):
        cmd = commands.add_parser(name, help=help_text)
        cmd.add_argument("--project", required=True, type=Path)
        cmd.add_argument("--table", required=True)
        cmd.add_argument("--changes", required=True, type=Path)
        cmd.add_argument("--expect-sha256", dest="expected", required=True)
        cmd.add_argument("--pid", type=int)
        cmd.add_argument("--open", dest="open_if_missing", action="store_true")
        cmd.add_argument("--save", action="store_true")
        cmd.add_argument("--close", dest="close_after", action="store_true")
        cmd.add_argument("--experimental", action="store_true")
        cmd.add_argument("--dry-run", action="store_true")
        cmd.add_argument("--backup-root", type=Path)
        if name == "instances-editor-edit":
            cmd.add_argument("--physical-select", action="store_true",
                             help="Move the real mouse pointer and single-click the exact instance row before reading or editing initial values; explicit opt-in")
    cmd = commands.add_parser(
        "object-dialog", help="Inspect the already-open normal new-program dialog"
    )
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--pid", type=int)
    cmd = commands.add_parser(
        "object-create-st",
        help="Create and initialize LiteST from an already-open dialog",
    )
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument(
        "--name", required=True, help="Dialog suffix; observed AutoShop adds SBR_"
    )
    cmd.add_argument("--source-file", required=True, type=Path)
    cmd.add_argument("--expect-dialog-sha256", dest="expected_dialog_sha256")
    cmd.add_argument("--pid", type=int)
    cmd.add_argument("--backup-root", type=Path)
    cmd.add_argument("--experimental", action="store_true")
    cmd.add_argument("--dry-run", action="store_true")
    cmd = commands.add_parser('object-plan', help='Plan IDE creation of a subprogram, FB, LiteST FC, structure, or named GVT')
    cmd.add_argument('--project', required=True, type=Path)
    cmd.add_argument('--kind', required=True, choices=('litest-st', 'ld-subprogram', 'litest-fb', 'ld-fb', 'litest-fc', 'structure', 'gvt'))
    cmd.add_argument('--name', required=True)
    cmd.add_argument('--source-file', type=Path, help='UTF-8 initial body for litest-st, litest-fb or litest-fc')
    cmd.add_argument('--members-file', type=Path, help='JSON list of initial scalar members (BOOL/INT/DINT/REAL/STRING or STRING<n>); required for structure')
    cmd.add_argument('--save-project', action='store_true', help='Explicitly save project registration after this new object; rejects dirty documents')
    cmd.add_argument('--pid', type=int)
    cmd.add_argument('--output', type=Path, help='New plan JSON path outside the native project')
    cmd = commands.add_parser('object-create', help='Execute an exact clean-project object creation plan using AutoShop')
    cmd.add_argument('--plan-file', required=True, type=Path)
    cmd.add_argument('--backup-root', type=Path)
    cmd.add_argument('--experimental', action='store_true')
    cmd = commands.add_parser(
        "build-baseline",
        help="Capture project hashes before user-triggered compilation",
    )
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--output", required=True, type=Path)
    cmd = commands.add_parser(
        "build-report",
        help="Import diagnostic text; does not trigger or certify compilation",
    )
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--log-file", required=True, type=Path)
    cmd.add_argument("--baseline-file", type=Path)
    cmd.add_argument(
        "--encoding", choices=("utf-8", "utf-8-sig", "gbk", "utf-16"), default="utf-8"
    )
    cmd.add_argument("--output", type=Path)
    cmd.add_argument("--limit", type=int, default=20)
    cmd = commands.add_parser('compile-run', help='Dispatch one offline Compile All and capture native and visual evidence',
        description='Compile in an exact open, clean AutoShop V4.12.0.3 project. Requires a closed-HCP baseline. '
                    'Reports the confirmed outcome, native diagnostics and verified source positions. '
                    'Counts warnings when the complete current compile pane can be verified.',
        epilog='Exit 0: confirmed success. Exit 2: confirmed failure or a fresh native ST error. '
               'Exit 3: visual review required. Exit 1: preflight failure, uncertain result, or pending closed registration.')
    cmd.add_argument('--project', required=True, type=Path)
    cmd.add_argument('--pid', required=True, type=int)
    cmd.add_argument('--registration-file', required=True, type=Path, help='Direct closed-HCP project registration baseline')
    cmd.add_argument('--save-plan', type=Path, help='Approved editor-save-plan for this open session')
    cmd.add_argument('--expect-save-plan-sha256', help='Canonical approved save-plan hash')
    cmd.add_argument('--save-result', type=Path, help='Completed editor-save-apply or editor-save-resume result.json')
    cmd.add_argument('--expect-save-result-sha256', help='SHA-256 of the completed save result file')
    cmd.add_argument('--output', required=True, type=Path, help='New evidence directory outside the project')
    cmd.add_argument('--timeout', type=int, default=60, help='Compile observation deadline in seconds (1..180, default 60)')
    cmd.add_argument('--experimental', action='store_true')
    cmd = commands.add_parser('compile-run-confirm', help='Verify closed HCP registration from a pending compile result')
    cmd.add_argument('--result-file', required=True, type=Path, help='The original compile-run result.json')
    cmd.add_argument('--expect-result-sha256', required=True, help='SHA-256 of that result.json file')
    cmd = commands.add_parser(
        "change-check", help="Preflight dependency-ordered source/table workspaces"
    )
    cmd.add_argument("--plan-file", required=True, type=Path)
    cmd = commands.add_parser(
        "change-run", help="Execute an explicit change group with backups and a journal"
    )
    cmd.add_argument("--plan-file", required=True, type=Path)
    cmd.add_argument("--journal", required=True, type=Path)
    cmd.add_argument("--pid", type=int)
    cmd.add_argument("--experimental", action="store_true")
    cmd = commands.add_parser(
        "source-read",
        help="Read bounded lines or literal matches from a source workspace",
    )
    cmd.add_argument("workspace", type=Path)
    cmd.add_argument("--start", type=int, default=1)
    cmd.add_argument("--end", type=int)
    cmd.add_argument("--search")
    cmd.add_argument("--context", type=int, default=2)
    cmd.add_argument("--limit", type=int, default=20)
    cmd.add_argument("--expect-sha256", dest="expected")
    cmd = commands.add_parser(
        "source-patch",
        help="Apply a hash-bound local source patch; native/editor unchanged",
    )
    cmd.add_argument("workspace", type=Path)
    cmd.add_argument("--patch-file", required=True, type=Path, help="JSON patch for text replacements or line comments")
    cmd.add_argument("--dry-run", action="store_true")
    cmd = commands.add_parser(
        "source-restore", help="Restore local source patch history with a safety backup"
    )
    cmd.add_argument("workspace", type=Path)
    cmd.add_argument("--saved", required=True, type=Path)
    cmd.add_argument("--expect-sha256", dest="expected", required=True)
    cmd = commands.add_parser(
        "code-query", help="Query disk declarations and conservative code relationships"
    )
    cmd.add_argument("--project", required=True, type=Path)
    start = cmd.add_mutually_exclusive_group(required=True)
    start.add_argument("--symbol")
    start.add_argument("--position-file", type=Path, default=argparse.SUPPRESS,
                       help="Use one captured body selection or caret in a matching --snapshot-file")
    cmd.add_argument("--expect-position-sha256", default=argparse.SUPPRESS,
                     help="SHA-256 from editor-position-capture, required with --position-file")
    cmd.add_argument("--snapshot-file", type=Path, default=argparse.SUPPRESS,
                     help="Overlay one editor-read --draft body snapshot on disk, without accessing live windows")
    cmd.add_argument("--project-registration-baseline", dest="registration_baseline", type=Path, default=argparse.SUPPRESS,
                     help="Verify the open project session for a captured body query")
    cmd.add_argument("--pid", type=int, default=argparse.SUPPRESS)
    cmd.add_argument("--cross-language", action="store_true", default=argparse.SUPPRESS,
                     help="For references, accesses, reads, writes or callers, include LD and EXECUTE with coverage totals")
    cmd.add_argument(
        "--relation",
        choices=(
            "definitions",
            "references",
            "type-users",
            "dependencies",
            "callers",
            "impact",
            "instances",
            "accesses",
            "reads",
            "writes",
        ),
        default="definitions",
    )
    cmd.add_argument("--limit", type=int, default=20)
    cmd.add_argument("--offset", type=int, default=0)
    cmd.add_argument("--include-ladder-calls", action="store_true", default=argparse.SUPPRESS,
                     help="With callers, include LD calls, EXECUTE source calls, named arguments and LD scan coverage")
    cmd = commands.add_parser(
        "code-context",
        help="Bounded AI context for definitions, instances and call candidates",
    )
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--symbol", required=True)
    cmd.add_argument("--max-items", type=int, default=20)
    cmd = commands.add_parser(
        "table-export", help="Export native STRU/GVT to a new table workspace"
    )
    cmd.add_argument("native", type=Path)
    cmd.add_argument("--workspace", required=True, type=Path)
    cmd = commands.add_parser("gvt-retention-read", help="Read retention for exact saved GVT variable names")
    cmd.add_argument("native", type=Path)
    cmd.add_argument("--name", dest="names", action="append", required=True)
    cmd = commands.add_parser(
        "table-check", help="Validate table operations and native baseline"
    )
    cmd.add_argument("workspace", type=Path)
    cmd.add_argument("--target", type=Path)
    cmd = commands.add_parser(
        "table-build", help="Build a new native STRU/GVT candidate"
    )
    cmd.add_argument("workspace", type=Path)
    cmd.add_argument("--output", required=True, type=Path)
    cmd.add_argument("--experimental", action="store_true")
    cmd = commands.add_parser(
        "table-apply", help="Apply native table changes after verified backup"
    )
    cmd.add_argument("workspace", type=Path)
    cmd.add_argument("--target", type=Path)
    cmd.add_argument("--experimental", action="store_true")
    cmd.add_argument("--backup-root", type=Path)
    for name in ("table-editor-read", "table-editor-close"):
        cmd = commands.add_parser(name, help="Read or safely close a STRU/GVT editor")
        cmd.add_argument("--project", required=True, type=Path)
        cmd.add_argument("--table", required=True)
        cmd.add_argument("--pid", type=int)
        if name == "table-editor-read":
            cmd.add_argument("--open", dest="open_if_missing", action="store_true")
            cmd.add_argument("--output", type=Path)
    cmd = commands.add_parser("editor-symbol-query", help="Read-only project query from the active ST, LiteST FB or FC selection or caret")
    cmd.add_argument("--project", type=Path, required=True)
    cmd.add_argument("--program", required=True)
    cmd.add_argument("--pid", type=int, required=True)
    cmd.add_argument("--project-registration-baseline", dest="registration_baseline", type=Path, required=True)
    cmd.add_argument("--relation", default="accesses",
                     choices=("accesses", "reads", "writes", "references", "callers", "definitions"))
    cmd.add_argument("--limit", type=int, default=20)
    cmd.add_argument("--offset", type=int, default=0)

    for name in ("table-draft-comment", "table-draft-undo"):
        cmd = commands.add_parser(name, help="Preview, apply or undo one additional comment on a dirty STRU tab without saving")
        cmd.add_argument("--project", required=True, type=Path)
        cmd.add_argument("--table", required=True)
        cmd.add_argument("--pid", required=True, type=int)
        cmd.add_argument("--registration-baseline", required=True, dest="registration", type=Path,
                         help="Original external registration file. Keep its adjacent draft history for the session.")
        cmd.add_argument("--backup-root", type=Path, help="External backup directory, required for writes")
        cmd.add_argument("--experimental", action="store_true")
        if name == "table-draft-comment":
            cmd.add_argument("--member", required=True)
            cmd.add_argument("--expected", required=True)
            cmd.add_argument("--value", required=True)
            cmd.add_argument("--expect-draft-sha256", help="Omit along with --experimental for preview")
        else:
            cmd.add_argument("--receipt", type=Path, required=True)
            cmd.add_argument("--expect-undo-sha256", required=True)

    cmd = commands.add_parser("table-editor-diff", help="Compare active GVT, structure, FB, FC or FBI declarations with disk")
    cmd.add_argument("--fbi-initial-instance", dest="initial_instances", action="append", default=[],
                     help="Select an existing FBI instance and compare its toolbox leaves (repeatable, changes selection)")
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--table", required=True)
    cmd.add_argument("--pid", required=True, type=int)
    cmd.add_argument("--registration-baseline", required=True, dest="registration", type=Path)
    cmd.add_argument("--offset", type=int, default=0)
    cmd.add_argument("--limit", type=int, default=50)
    cmd.add_argument("--output", type=Path, help="New complete JSON difference report outside the project")
    cmd = commands.add_parser(
        "table-editor-edit", help="Apply table workspace changes through AutoShop",
        description="Preview or edit registered table declarations through AutoShop. Structure member renames "
                    "require a project registration baseline. Use the closed-project rename plan when "
                    "preflight identifies associated initializer keys to update.",
    )
    cmd.add_argument("workspace", type=Path)
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--table", required=True)
    cmd.add_argument("--pid", type=int)
    cmd.add_argument("--open", dest="open_if_missing", action="store_true")
    cmd.add_argument("--save", action="store_true")
    cmd.add_argument("--close", dest="close_after", action="store_true")
    cmd.add_argument("--experimental", action="store_true")
    cmd.add_argument("--dry-run", action="store_true")
    cmd.add_argument("--backup-root", type=Path)
    cmd = commands.add_parser(
        "project-summary",
        help="Bounded AI project inventory without full tables or sources",
    )
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--limit", type=int, default=20)
    cmd.add_argument("--offset", type=int, default=0)
    cmd = commands.add_parser("project-diff", help="Compare two independently saved and closed AutoShop projects",
        description="Compare registration, saved objects, device comments and Modbus TCP configuration by project-relative path.")
    cmd.add_argument("--left", required=True, type=Path)
    cmd.add_argument("--right", required=True, type=Path)
    cmd.add_argument("--offset", type=int, default=0)
    cmd.add_argument("--limit", type=int, default=30)
    cmd.add_argument("--output", type=Path, help="New complete JSON report outside both projects")
    cmd.add_argument("--markdown", type=Path, help="New Markdown summary outside both projects")
    cmd = commands.add_parser("project-editor-diff", help="Compare unsaved tabs in one AutoShop session with disk")
    review = cmd.add_mutually_exclusive_group()
    review.add_argument("--review", action="store_true", default=argparse.SUPPRESS,
                        help="Review all open documents and disk changes within registration native hashes")
    review.add_argument("--review-baseline", type=Path, default=argparse.SUPPRESS,
                        help="Review all open documents against a complete closed project relative-path SHA256 map")
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--pid", required=True, type=int)
    cmd.add_argument("--registration-baseline", required=True, dest="registration", type=Path)
    cmd.add_argument("--disk-change", dest="disk_changes", action="append", default=[], metavar="PATH=SHA256",
                     help="Read an exact changed disk version for an already-open registered tab")
    cmd.add_argument("--offset", type=int, default=0)
    cmd.add_argument("--limit", type=int, default=20)
    cmd.add_argument("--output", type=Path, help="New complete JSON report outside the project")
    cmd = commands.add_parser(
        "scan", help="Read-only project/program/FB variable inventory"
    )
    cmd.add_argument("project", type=Path)
    cmd.add_argument("--output", type=Path)
    for name in ("editor-open", "editor-read", "editor-close"):
        cmd = commands.add_parser(
            name, help="Explicit Windows document " + name.split("-")[1]
        )
        cmd.add_argument("--project", required=True, type=Path)
        cmd.add_argument("--program", required=True)
        cmd.add_argument("--pid", type=int)
        if name == "editor-read":
            cmd.add_argument("--open", dest="open_if_missing", action="store_true")
            cmd.add_argument("--draft", action="store_true",
                             help="Read an already open body draft with an explicit project registration baseline")
            cmd.add_argument("--output", type=Path)
            cmd.add_argument("--registration-receipt", type=Path)
    cmd = commands.add_parser("registration-capture", help="Experimental direct-HCP receipt; target project must already be closed")
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--program", required=True)
    cmd.add_argument("--pid", type=int)
    cmd.add_argument("--output", required=True, type=Path)
    cmd = commands.add_parser(
        "editor-save", help="Save exact captured editor snapshot, with backup/readback"
    )
    cmd.add_argument("snapshot_file", type=Path)
    cmd.add_argument("--pid", type=int)
    cmd.add_argument("--close", dest="close_after", action="store_true")
    cmd.add_argument("--backup-root", type=Path)
    cmd = commands.add_parser("editor-save-plan", help="Preview saving selected open program, ladder or table drafts")
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--pid", type=int)
    cmd.add_argument("--program", dest="programs", action="append", required=True,
                     help="Exact open tab name; repeat for each selected program, GVT, structure or FBI")
    cmd.add_argument("--fbi-initial-instance", dest="initial_instances", action="append", default=[],
                     help="Read and verify initializer members of this exact instance, including supported nested project FBs")
    cmd.add_argument("--ladder-buffer-receipt", dest="ladder_buffers", nargs=2, action="append", default=[],
                     metavar=("PATH", "SHA256"), help="Include a verified graph or EXECUTE source buffer for a selected LD tab")
    cmd.add_argument("--project-registration-baseline", required=True, type=Path)
    cmd.add_argument("--output", required=True, type=Path, help="New save plan JSON outside the project")
    cmd = commands.add_parser("editor-save-apply", help="Save only the confirmed list of open drafts")
    cmd.add_argument("plan_file", type=Path)
    cmd.add_argument("--project-registration-baseline", required=True, type=Path)
    cmd.add_argument("--expect-plan-sha256", required=True)
    cmd.add_argument("--output", required=True, type=Path, help="New receipt directory outside the project")
    cmd.add_argument("--backup-root", type=Path)
    cmd = commands.add_parser("editor-save-resume", help="Verify a prior save run and save only unsent approved drafts")
    cmd.add_argument("plan_file", type=Path)
    cmd.add_argument("--project-registration-baseline", required=True, type=Path)
    cmd.add_argument("--expect-plan-sha256", required=True)
    cmd.add_argument("--run-file", required=True, type=Path, help="Prior run.json checkpoint")
    cmd.add_argument("--expect-run-sha256", required=True, help="SHA-256 of the prior run.json bytes")
    cmd.add_argument("--output", required=True, type=Path, help="New continuation receipt directory outside the project")
    cmd.add_argument("--backup-root", type=Path)
    cmd = commands.add_parser('editor-replace-plan', help='Preview literal replacements across selected open bodies')
    cmd.add_argument('--project', required=True, type=Path)
    cmd.add_argument('--pid', required=True, type=int)
    cmd.add_argument('--request', dest='request_file', required=True, type=Path)
    cmd.add_argument('--project-registration-baseline', required=True, type=Path)
    cmd.add_argument('--output', required=True, type=Path)
    cmd = commands.add_parser('editor-replace-apply', help='Apply or continue a verified replacement plan in editor buffers')
    cmd.add_argument('plan_file', type=Path)
    cmd.add_argument('--expect-plan-sha256', required=True)
    cmd.add_argument('--project-registration-baseline', required=True, type=Path)
    cmd.add_argument('--output', required=True, type=Path, help='New result directory outside the project')
    cmd.add_argument('--resume-run', type=Path, help='Exact previous replacement run.json')
    cmd.add_argument('--expect-run-sha256', help='SHA-256 of the previous run.json bytes')
    cmd.add_argument('--backup-root', type=Path)
    cmd.add_argument('--experimental', action='store_true')
    cmd = commands.add_parser('editor-find', help='Search an exact live ST draft and optionally generate a range patch')
    cmd.add_argument('snapshot_file', type=Path, help='Snapshot from editor-read --draft')
    cmd.add_argument('--project-registration-baseline', required=True, type=Path)
    cmd.add_argument('--pid', type=int)
    cmd.add_argument('--search', required=True, help='Literal text on one line')
    cmd.add_argument('--ignore-case', action='store_true')
    cmd.add_argument('--whole-word', action='store_true')
    cmd.add_argument('--region', choices=LITERAL_REGIONS, default='all', help='Search all text or one lexical region')
    cmd.add_argument('--offset', type=int, default=0, help='Skip this many matches in the listing')
    cmd.add_argument('--limit', type=int, default=20)
    selection = cmd.add_mutually_exclusive_group()
    selection.add_argument('--match', dest='selected', type=int, action='append', default=[],
                           help='One-based match number across the complete search, repeatable')
    selection.add_argument('--all', dest='replace_all', action='store_true', help='Prepare replacements for all matches')
    cmd.add_argument('--replace', dest='replacement', help='Replacement text, including an empty string to delete')
    cmd.add_argument('--patch-output', type=Path, help='New range patch for editor-patch')
    cmd = commands.add_parser("editor-patch", help="Preview or patch an exact captured editor draft without saving")
    cmd.add_argument("snapshot_file", type=Path)
    cmd.add_argument("--patch", dest="patch_file", required=True, type=Path,
                     help="JSON patch for replacements or line comments in the captured draft")
    cmd.add_argument("--project-registration-baseline", required=True, type=Path)
    cmd.add_argument("--output", type=Path, help="New editor snapshot to pass to editor-save")
    cmd.add_argument("--pid", type=int)
    cmd.add_argument("--dry-run", action="store_true")
    cmd.add_argument("--experimental", action="store_true")
    cmd.add_argument("--backup-root", type=Path)
    cmd = commands.add_parser("editor-comment", help="Comment or uncomment the lines of a captured body selection")
    cmd.add_argument("snapshot_file", type=Path, help="Draft snapshot matching the captured selection")
    cmd.add_argument("position_file", type=Path, help="Body receipt from editor-position-capture")
    cmd.add_argument("--expect-position-sha256", required=True)
    cmd.add_argument("--action", choices=("comment", "uncomment"), required=True)
    cmd.add_argument("--project-registration-baseline", required=True, type=Path)
    cmd.add_argument("--output", type=Path, help="New editor snapshot after the operation")
    cmd.add_argument("--pid", type=int)
    cmd.add_argument("--dry-run", action="store_true")
    cmd.add_argument("--experimental", action="store_true")
    cmd.add_argument("--backup-root", type=Path)
    cmd = commands.add_parser("editor-patch-undo", help="Restore the exact pre-patch body of one unsaved editor patch")
    cmd.add_argument("patch_backup", type=Path, help="Backup directory returned by editor-patch")
    cmd.add_argument("--expect-undo-sha256", required=True, help="Backup digest returned by editor-patch")
    cmd.add_argument("--project-registration-baseline", required=True, type=Path)
    cmd.add_argument("--output", type=Path, help="New editor snapshot after undo")
    cmd.add_argument("--pid", type=int)
    cmd.add_argument("--dry-run", action="store_true")
    cmd.add_argument("--experimental", action="store_true")
    cmd.add_argument("--backup-root", type=Path)
    cmd = commands.add_parser("editor-goto", help="Open or activate a registered object and verify its editor position")
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--program", help="Registered object name (exact native file also accepted for --symbol and --declaration)")
    cmd.add_argument("--pid", type=int)
    cmd.add_argument("--project-registration-baseline", required=True, type=Path)
    position = cmd.add_mutually_exclusive_group(required=True)
    position.add_argument("--line", type=int, help="One-based ST, LiteST FB or FC body line")
    position.add_argument("--network", type=int, help="One-based ordinal in a clean LD program or LD FB")
    position.add_argument("--declaration", help="Exact declaration name in a LiteST FB, FC, structure, GVT or FBI")
    position.add_argument("--symbol", help="Saved identifier or owner-qualified symbol")
    cmd.add_argument("--relation", choices=('definitions', 'references', 'callers', 'accesses', 'reads', 'writes'),
                     help="Symbol relation (default: definitions)")
    cmd.add_argument("--match", type=int, help="Explicit one-based symbol match ordinal")
    cmd.add_argument("--list-matches", action="store_true", help="Inspect saved symbol matches without changing the editor position")
    cmd.add_argument("--offset", type=int, help="Zero-based offset for --list-matches")
    cmd.add_argument("--remember-origin", type=Path, help="Capture the active original position before a --symbol jump")
    cmd.add_argument("--column", type=int, help="One-based Unicode code-point column for --line (default: 1)")
    cmd.add_argument("--expect-source-sha256", help="Reject a live body whose current hash differs (--line)")
    cmd.add_argument("--expect-native-sha256", help="Reject a target whose saved hash differs (--network or --declaration)")
    cmd.add_argument("--output", type=Path, help="Write viewport evidence to a new PNG outside the project (--network)")
    cmd.add_argument("--open", dest="open_if_missing", action="store_true")
    cmd = commands.add_parser("editor-position-capture", help="Capture the active body or selected LD network without navigation")
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--pid", type=int)
    cmd.add_argument("--project-registration-baseline", required=True, type=Path)
    cmd.add_argument("--output", required=True, type=Path, help="New editor position JSON outside the project")
    cmd = commands.add_parser("editor-position-return", help="Return to a verified position in the same AutoShop session")
    cmd.add_argument("position_file", type=Path)
    cmd.add_argument("--pid", type=int)
    cmd.add_argument("--project-registration-baseline", required=True, type=Path)
    cmd.add_argument("--expect-position-sha256", required=True)
    cmd = commands.add_parser(
        "editor-variables",
        help="Explicit FB variable changes through the editor (Windows)",
        description="Edit FB or FC declarations. On V4.12.0.3 Easy522, use a VAR with an exact "
                    "registered 6.2 LiteST FB type and a null initializer to add a local instance inside an LD FB.",
    )
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--program", required=True)
    cmd.add_argument("--pid", type=int)
    cmd.add_argument("--changes", required=True, type=Path)
    cmd.add_argument("--expect-sha256", required=True, dest="expected")
    cmd.add_argument("--open", dest="open_if_missing", action="store_true")
    cmd.add_argument("--save", action="store_true")
    cmd.add_argument("--close", dest="close_after", action="store_true")
    cmd.add_argument("--experimental", action="store_true")
    cmd.add_argument("--dry-run", action="store_true")
    cmd.add_argument("--backup-root", type=Path)
    cmd.add_argument("--system-definitions-dir", type=Path,
                     help="Use the selected AutoShop installation's xml directory for system structure inputs")
    cmd = commands.add_parser(
        "export", help="Export native ST or supported FB/FC to a new workspace"
    )
    cmd.add_argument("native", type=Path)
    cmd.add_argument("--workspace", required=True, type=Path)
    cmd = commands.add_parser("check", help="Check workspace and target baseline")
    cmd.add_argument("workspace", type=Path)
    cmd.add_argument("--target", type=Path)
    cmd.add_argument("--method", choices=("file", "editor"), default="file")
    cmd = commands.add_parser(
        "build", help="Generate a new candidate native ST/FB file"
    )
    cmd.add_argument("workspace", type=Path)
    cmd.add_argument("--output", required=True, type=Path)
    cmd.add_argument("--experimental", action="store_true")
    cmd = commands.add_parser(
        "apply", help="Replace a baseline-matching target after verified backup"
    )
    cmd.add_argument("workspace", type=Path)
    cmd.add_argument("--target", type=Path)
    cmd.add_argument("--experimental", action="store_true")
    cmd.add_argument("--backup-root", type=Path)
    cmd = commands.add_parser("backup", help="Create a unique verified backup")
    cmd.add_argument("native", type=Path)
    cmd.add_argument("--backup-root", type=Path)
    cmd = commands.add_parser(
        "restore", help="Restore a backup, first backing up current target"
    )
    cmd.add_argument("saved", type=Path)
    cmd.add_argument("--expect-sha256", required=True, dest="expected")
    cmd.add_argument("--target", type=Path)
    cmd.add_argument("--backup-root", type=Path)
    cmd = commands.add_parser(
        "editor-sync",
        help="Update one open AutoShop editor buffer; user saves afterward (Windows)",
    )
    cmd.add_argument("workspace", type=Path)
    cmd.add_argument("--project", required=True, type=Path)
    cmd.add_argument("--program", required=True)
    cmd.add_argument("--pid", type=int)
    cmd.add_argument("--dry-run", action="store_true")
    cmd.add_argument("--experimental", action="store_true")
    cmd.add_argument("--backup-root", type=Path)
    cmd.add_argument("--open", dest="open_if_missing", action="store_true")
    cmd.add_argument("--save", action="store_true")
    cmd.add_argument("--close", dest="close_after", action="store_true")
    cmd.add_argument("--registration-receipt", type=Path)
    cmd = commands.add_parser('project-registration-capture', help='Capture a closed direct-HCP project baseline; does not close or save')
    cmd.add_argument('--project', required=True, type=Path)
    cmd.add_argument('--pid', required=True, type=int)
    cmd.add_argument('--output', required=True, type=Path)
    cmd = commands.add_parser('project-session-read', help='Observe AutoShop tabs, unsaved edits and dialogs without UI actions')
    cmd.add_argument('--project', required=True, type=Path, help='Exact existing HCP file')
    cmd.add_argument('--pid', type=int)
    cmd = commands.add_parser('project-lifecycle', help='Open, close or reopen one explicitly authorized AutoShop project')
    cmd.add_argument('action', choices=('open', 'close', 'reopen'))
    cmd.add_argument('--project', required=True, type=Path, help='Exact absolute HCP path')
    cmd.add_argument('--pid', required=True, type=int)
    cmd.add_argument('--expect-snapshot-sha256', required=True, help='Fresh project-session-read session hash')
    cmd.add_argument('--authorization-file', type=Path, help='Task-specific authorization recorded after user consent')
    cmd.add_argument('--expect-authorization-sha256', help='Frozen authorization file SHA-256')
    cmd.add_argument('--output', required=True, type=Path, help='New audit and backup directory outside the project')
    cmd.add_argument('--timeout', type=float, default=15)
    for name in ('scan', 'project-summary', 'code-context', 'editor-open', 'editor-read', 'editor-close',
                 'editor-save', 'editor-sync',
                 'editor-variables', 'editor-declarations-delete', 'table-editor-read', 'table-editor-edit',
                 'instances-editor-read', 'instances-editor-add', 'instances-editor-edit',
                 'instances-editor-initial-read', 'object-plan'):
        commands.choices[name].add_argument('--project-registration-baseline', type=Path,
            help='Explicit closed-HCP project baseline, independently checked against the live tree')
    return root


def emit(value: dict, stream=None) -> None:
    # Escaping non-ASCII avoids failure on legacy Windows console encodings.
    print(json.dumps(value, ensure_ascii=True), file=stream or sys.stdout)


def _offline_command(command, args):
    """Developer CLI only; complete batch receipts remain in backup JSON files."""
    from autoshop_bridge.workflows import offline

    args = dict(args)
    if command in {"offline-apply", "offline-restore"}:
        if not args.pop("experimental"):
            raise BridgeError("Offline apply/restore requires --experimental and a closed target project.")
    if "changes" in args:
        args["changes_file"] = args.pop("changes")
    result = getattr(offline, command[len("offline-"):])(**args)
    summary = {key: result[key] for key in (
        "status", "workspace", "manifest", "protected_files", "registration_source",
        "excluded_nonfile_registration_count", "declared_missing_count",
        "plan", "plan_sha256", "receipt", "receipt_sha256", "backup_run", "validation", "qualification", "error", "error_code", "error_context",
        "deletion_preflight_scope", "reference_check", "compile_pending", "cascade", "instance_type_choices",
        "system_type_samples", "gvt_type_changes", "gvt_structure_initial_changes",
        "gvt_order_changes", "gvt_monitor_changes", "declaration_type_changes",
        "gvt_renames", "automatic_reference_updates", "explicit_source_targets", "project_call_inputs", "source_patches",
    ) if key in result}
    if isinstance(summary.get("manifest"), dict):
        del summary["manifest"]
    for key in ("written", "attempted", "backups", "targets"):
        if key in result:
            summary[key + "_count"] = len(result[key])
    return summary


def main(argv=None) -> int:
    args = vars(parser().parse_args(argv))
    value = args.pop('project_registration_baseline', None)
    draft = args.pop('draft', False)
    result = None
    try:
        if args['command'] == 'object-create':
            from autoshop_bridge.storage import read_json
            from autoshop_bridge.workflows.object_creation import validate_plan
            plan = read_json(args['plan_file'])
            validate_plan(plan)
            value = plan['baseline'].get('project_registration_baseline')
        if draft:
            if value is None or args['open_if_missing'] or args['registration_receipt'] is not None:
                raise BridgeError('editor-read --draft requires --project-registration-baseline and an already open tab.')
            from autoshop_bridge.windows.project_registration import read_draft
            result = read_draft(value, project=args['project'], program=args['program'],
                                pid=args['pid'], output=args['output'])
            code = 0
        elif value is not None and args['command'] == 'editor-save':
            from autoshop_bridge.windows.project_registration import save_draft
            result = save_draft(value, args['snapshot_file'], pid=args['pid'],
                                close_after=args['close_after'], backup_root=args['backup_root'])
            code = 2 if result['status'] == 'partial' else 0
        elif args['command'] in ('editor-save-plan', 'editor-save-apply', 'editor-save-resume'):
            from autoshop_bridge.workflows import editor_save_list
            operation = {'editor-save-plan': editor_save_list.plan, 'editor-save-apply': editor_save_list.apply,
                         'editor-save-resume': editor_save_list.resume}[args['command']]
            result = operation(value, **{key: item for key, item in args.items() if key != 'command'})
            code = {'partial': 2, 'editor_save_list_refused': 1}.get(result['status'], 0)
        elif args['command'] in ('editor-replace-plan', 'editor-replace-apply'):
            from autoshop_bridge.workflows import editor_replace_list
            operation = editor_replace_list.plan if args['command'].endswith('-plan') else editor_replace_list.apply
            result = operation(value, **{key: item for key, item in args.items() if key != 'command'})
            code = {'partial': 2, 'editor_replace_refused': 1}.get(result['status'], 0)
        elif args['command'] in ('editor-find', 'editor-patch', 'editor-comment', 'editor-patch-undo'):
            from autoshop_bridge.workflows import editor_draft
            operations = {'editor-find': editor_draft.find_draft, 'editor-patch': editor_draft.patch_draft,
                          'editor-comment': editor_draft.comment_draft,
                          'editor-patch-undo': editor_draft.undo_patch}
            operation = operations[args['command']]
            result = operation(value, **{key: item for key, item in args.items() if key != 'command'})
            code = 2 if result['status'] == 'partial' else 0
        elif args['command'] in ('editor-position-capture', 'editor-position-return'):
            from autoshop_bridge.workflows import editor_positions
            operation = editor_positions.capture if args['command'] == 'editor-position-capture' else editor_positions.restore
            result = operation(value, **{key: item for key, item in args.items() if key != 'command'})
            code = 2 if result['status'] == 'partial' else 0
        elif args['command'] == 'editor-goto':
            from autoshop_bridge.workflows.editor_navigation import goto_declaration, goto_line, goto_network, goto_symbol
            options = {key: item for key, item in args.items() if key != 'command' and item is not None}
            if 'symbol' in options:
                if options.keys() & {'column', 'expect_source_sha256', 'expect_native_sha256', 'output'}:
                    raise BridgeError('Symbol navigation derives the saved position and hashes from registration.')
                result = goto_symbol(value, **options)
            else:
                if options.pop('list_matches') or options.keys() & {'relation', 'match', 'offset', 'remember_origin'}:
                    raise BridgeError('Relation, match, list and origin options require --symbol.')
                if 'program' not in options:
                    raise BridgeError('Explicit line, network or declaration navigation requires --program.')
                if 'declaration' in options:
                    if options.keys() & {'column', 'expect_source_sha256', 'output'}:
                        raise BridgeError('Column and source hash require --line; viewport output requires --network.')
                    result = goto_declaration(value, **options)
                elif 'network' in options:
                    if options.keys() & {'column', 'expect_source_sha256'}:
                        raise BridgeError('Column and source hash require --line.')
                    result = goto_network(value, **options)
                else:
                    if options.keys() & {'output', 'expect_native_sha256'}:
                        raise BridgeError('Viewport output requires --network; native hash requires --network or --declaration.')
                    result = goto_line(value, **options)
            code = {'partial': 2, 'symbol_navigation_unresolved': 1}.get(result['status'], 0)
        elif value is not None:
            if args.get('registration_receipt') is not None:
                raise BridgeError('Choose either a target-content receipt or a project registration baseline.')
            from autoshop_bridge.windows.project_registration import ProjectRegistrationScope
            from autoshop_bridge.projects.registration_baseline import load
            receipt = load(value)
            allowed = []
            command = args['command']
            writable_suffixes = {
                'editor-sync': {'.st', '.fb', '.fc'},
                'editor-variables': {'.fb', '.fc'},
                'table-editor-edit': {'.stru', '.gvt'},
                'instances-editor-add': {'.fbi'},
                'instances-editor-edit': {'.fbi'},
            }
            if command == 'editor-declarations-delete':
                writable_suffixes[command] = {'.' + args['kind']}
            if command in writable_suffixes:
                target = args.get('program') or args.get('table')
                suffixes = writable_suffixes[command]
                from autoshop_bridge.projects.inventory import member_path
                allowed = ['/'.join(member_path(row['file'])) for row in receipt['registration_rows']
                           if row['file'] and Path(row['file']).suffix.lower() in suffixes
                           and (row['caption'] == target or Path(row['file']).stem == target)]
                if len(allowed) != 1:
                    raise BridgeError('Registration command requires one exact captured native target.')
            provider = ProjectRegistrationScope(receipt, args.get('project'), args.get('pid'), allowed_targets=allowed)
            with provider.entered():
                code, result = _dispatch(args)
                provider.accept_verified_result(result)
        else:
            code, result = _dispatch(args)
        emit(result, sys.stderr if result['status'] == 'error' else None)
        return code
    except (BridgeError, OSError) as exc:
        failure = dict(status='error', error=str(exc))
        if getattr(exc, 'code', None):
            failure.update(error_code=exc.code, error_context=dict(getattr(exc, 'context', {})))
        if result is not None:
            failure.update(operation_result=result, operation_may_have_completed=True)
        emit(failure, sys.stderr)
        return 1


def _dispatch(args):
    command = args.pop("command")
    try:
        if command.startswith("ladder-network-"):
            from autoshop_bridge.workflows import ladder_network
            handler = {"ladder-network-plan": ladder_network.plan, "ladder-network-apply": ladder_network.apply,
                       "ladder-network-editor-save": ladder_network.save_editor,
                       "ladder-network-execute-confirm": ladder_network.confirm_execute}
            result = handler[command](**args)
        elif command == "ladder-editor-diff":
            from autoshop_bridge.workflows.ladder_network import editor_diff
            result = editor_diff(**args)
        elif command == "editor-symbol-query":
            from autoshop_bridge.workflows.editor_symbol_query import editor_symbol_query
            result = editor_symbol_query(**args)
        elif command in ("table-draft-comment", "table-draft-undo"):
            from autoshop_bridge.workflows import table_draft
            result = (table_draft.comment if command == "table-draft-comment" else table_draft.undo)(**args)
        elif command == "table-editor-diff":
            from autoshop_bridge.workflows.table_diff import editor_diff
            result = editor_diff(**args)
        elif command == "project-diff":
            from autoshop_bridge.workflows.project_diff import compare
            result = compare(**args)
        elif command == "project-editor-diff":
            from autoshop_bridge.workflows.project_editor_diff import compare
            result = compare(**args)
        elif command.startswith("gvt-device-"):
            from autoshop_bridge.workflows import gvt_device
            handlers = {"gvt-device-read": gvt_device.read, "gvt-device-plan": gvt_device.plan,
                        "gvt-device-apply": gvt_device.apply}
            result = handlers[command](**args)
        elif command in ("compile-run", "compile-run-confirm"):
            from autoshop_bridge.workflows import compile_run
            result = (compile_run.run if command == "compile-run" else compile_run.confirm)(**args)
            code = {"compile_succeeded": 0, "compile_failed": 2, "compile_native_error_observed": 2,
                    "compile_visual_review_required": 3}.get(result["status"], 1)
            return code, result
        elif command in ("offline-import-plan", "offline-import-apply"):
            from autoshop_bridge.workflows import object_import
            result = (object_import.plan if command.endswith("-plan") else object_import.apply)(**args)
        elif command in ('offline-copy-plan', 'offline-copy-apply'):
            from autoshop_bridge.workflows import object_copy
            result = (object_copy.plan if command.endswith('-plan') else object_copy.apply)(**args)
        elif command in ('offline-program-plan', 'offline-program-apply'):
            from autoshop_bridge.workflows import program_maintenance
            result = (program_maintenance.plan if command.endswith('-plan') else program_maintenance.apply)(**args)
        elif command in ('editor-program-plan', 'editor-program-apply', 'editor-program-verify'):
            from autoshop_bridge.workflows import editor_program
            operation = {'editor-program-plan': editor_program.plan, 'editor-program-apply': editor_program.apply,
                         'editor-program-verify': editor_program.verify}[command]
            result = operation(**args)
        elif command in ('program-folder-read', 'program-folder-plan', 'program-folder-apply'):
            from autoshop_bridge.workflows import program_folder
            operation = {'program-folder-read': program_folder.read, 'program-folder-plan': program_folder.plan,
                         'program-folder-apply': program_folder.apply}[command]
            result = operation(**args)
        elif command in ('editor-program-folder-apply', 'editor-program-folder-verify'):
            from autoshop_bridge.workflows import editor_program_folder
            result = (editor_program_folder.apply if command.endswith('-apply') else editor_program_folder.verify)(**args)
        elif command in ("offline-fb-plan", "offline-fb-create", "offline-st-plan", "offline-st-create",
                         "offline-ld-plan", "offline-ld-create", "offline-ld-fb-plan", "offline-ld-fb-create",
                         "offline-fc-plan", "offline-fc-create",
                         "offline-stru-plan", "offline-stru-create", "offline-gvt-plan", "offline-gvt-create"):
            from autoshop_bridge.projects import litest_registration
            from autoshop_bridge.workflows import offline_fb_creation
            if command == "offline-fb-plan":
                result = offline_fb_creation.plan(**args)
            elif command == "offline-st-plan":
                result = offline_fb_creation.plan_subprogram(**args)
            elif command == "offline-ld-plan":
                result = offline_fb_creation.plan_ld_subprogram(**args)
            elif command == "offline-ld-fb-plan":
                result = offline_fb_creation.plan_ld_fb(**args)
            elif command == "offline-fc-plan":
                result = offline_fb_creation.plan_fc(**args)
            elif command == "offline-stru-plan":
                result = offline_fb_creation.plan_structure(**args)
            elif command == 'offline-gvt-plan':
                result = offline_fb_creation.plan_gvt(**args)
            else:
                if not args.pop("experimental"):
                    raise BridgeError("Offline creation requires --experimental and a closed project.")
                profile = {"offline-fb-create": litest_registration.PROFILE,
                           "offline-st-create": litest_registration.ST_PROFILE,
                           "offline-ld-create": litest_registration.LD_PROFILE,
                           "offline-ld-fb-create": litest_registration.LD_FB_PROFILE,
                           "offline-fc-create": litest_registration.FC_PROFILE,
                           "offline-stru-create": litest_registration.STRUCTURE_PROFILE,
                           "offline-gvt-create": litest_registration.GVT_PROFILE}[command]
                result = offline_fb_creation.apply(**args, profile=profile)
        elif command.startswith("structure-rename-"):
            from autoshop_bridge.workflows import structure_rename
            if command.endswith("apply") and not args.pop("experimental"):
                raise BridgeError("Structure rename apply requires --experimental and a closed project.")
            result = getattr(structure_rename, command[len("structure-rename-"):])(**args)
            result = {k:v for k,v in result.items() if k not in ("manifest", "before_hashes", "after_hashes", "backups")}
        elif command == "declarations-read":
            from autoshop_bridge.workflows import declarations
            result = declarations.read(**args)
            if args["output"] is not None:
                result = {key: result[key] for key in (
                    "status", "kind", "declcount", "native_sha256", "read_only")}
                result["output"] = str(args["output"].resolve())
        elif command in ("declarations-review", "declarations-review-check"):
            from autoshop_bridge.workflows import declaration_review
            handler = declaration_review.export if command == "declarations-review" else declaration_review.check
            result = handler(**args)
        elif command == "gvt-retention-read":
            from autoshop_bridge.workflows import declarations
            result = declarations.read_gvt_retention(**args)
        elif command.startswith(("modbus-rtu-", "axis-settings-")):
            from autoshop_bridge.workflows import hardware
            family, action = command.rsplit("-", 1)
            result = {"read": hardware.read, "plan": hardware.plan, "apply": hardware.apply}[action](family, **args)
        elif command == "axis-read":
            from autoshop_bridge.projects import ethercat_pdo
            result = ethercat_pdo.read_axes(**args)
        elif command == "ethercat-pdo-read":
            from autoshop_bridge.projects import ethercat_pdo
            result = ethercat_pdo.read(**args)
        elif command == "project-dependencies-read":
            from autoshop_bridge.projects import dependencies
            result = dependencies.read(**args)
        elif command.startswith("device-comments-editor-"):
            from autoshop_bridge.workflows import device_comment_editor
            result = getattr(device_comment_editor, command.removeprefix("device-comments-editor-"))(**args)
        elif command.startswith("device-comments-"):
            from autoshop_bridge.workflows import device_comments
            result = getattr(device_comments, command.removeprefix("device-comments-"))(**args)
        elif command == "gvt-rename-impact":
            from autoshop_bridge.workflows.gvt_impact import review
            result = review(**args)
        elif command.startswith("modbus-tcp-editor-"):
            from autoshop_bridge.workflows import modbus_editor
            result = getattr(modbus_editor, command.removeprefix("modbus-tcp-editor-").replace("-", "_"))(**args)
        elif command.startswith("modbus-tcp-"):
            from autoshop_bridge.workflows import modbus_tcp
            operation = {"modbus-tcp-read": modbus_tcp.read, "modbus-tcp-review": modbus_tcp.review,
                         "modbus-tcp-estimate": modbus_tcp.estimate,
                         "modbus-tcp-usage": modbus_tcp.usage,
                         "modbus-tcp-find": modbus_tcp.find_usage,
                         "modbus-tcp-diff": modbus_tcp.diff,
                         "modbus-tcp-import-plan": modbus_tcp.plan, "modbus-tcp-import-apply": modbus_tcp.apply,
                         "modbus-tcp-import-batch-plan": modbus_tcp.batch_plan,
                         "modbus-tcp-edit-plan": modbus_tcp.edit_plan, "modbus-tcp-edit-apply": modbus_tcp.edit_apply,
                         "modbus-tcp-connection-plan": modbus_tcp.connection_plan,
                         "modbus-tcp-connection-apply": modbus_tcp.connection_apply,
                         "modbus-tcp-restore": modbus_tcp.restore}[command]
            result = operation(**args)
        elif command == "editor-declarations-delete":
            from autoshop_bridge.workflows import declarations
            experimental = args.pop("experimental")
            if not args["dry_run"] and not experimental:
                raise BridgeError("Declaration deletion requires --experimental before connecting or writing.")
            declarations.validate_hash(args["expected_sha256"])
            args["document"] = declarations.read_changes(args.pop("changes"))
            if args["dry_run"]:
                args["open_if_missing"] = False
            from autoshop_bridge.windows.declaration_edit import edit
            result = edit(**args)
        elif command == "instances-editor-edit":
            from autoshop_bridge.windows.instance_edit import edit
            result = edit(**args)
        elif command == "instances-editor-initial-read":
            from autoshop_bridge.windows.instance_edit import read_initial
            result = read_initial(**args)
        elif command == 'project-registration-capture':
            from autoshop_bridge.windows.project_registration import capture_project_registration
            result = capture_project_registration(**args)
        elif command == 'project-session-read':
            from autoshop_bridge.windows.session_observation import read
            result = read(**args)
            return (0 if result['observation_complete'] else 1), result
        elif command == 'project-lifecycle':
            from autoshop_bridge.workflows.project_lifecycle import execute
            result = execute(**args)
            if result['status'] in ('project_lifecycle_stopped', 'project_lifecycle_cleanup_failed'):
                return (2 if result['dispatched'] else 1), result
        elif command == "registration-capture":
            from autoshop_bridge.windows.registration_observer import capture_registration
            result = capture_registration(**args)
        else:
            result = (_offline_command(command, args) if command.startswith("offline-")
                      else getattr(service, command.replace("-", "_"))(**args))
    except (BridgeError, OSError) as exc:
        failure = {"status": "error", "error": str(exc)}
        if command.startswith(("offline-", "modbus-tcp-", "modbus-rtu-", "axis-settings-", "gvt-device-", "declarations-review", "device-comments-")):
            from autoshop_bridge.projects.offline_guard import error_code
            failure["error_code"] = error_code(exc)
            if getattr(exc, "context", None) is not None:
                failure["error_context"] = dict(exc.context)
            if getattr(exc, "requires_close_entire_project", False):
                failure["requires_close_entire_project"] = True
        elif getattr(exc, "code", None):
            failure["error_code"] = exc.code
            if getattr(exc, "context", None):
                failure["error_context"] = dict(exc.context)
            if command.startswith("ladder-network-") and getattr(exc, "requires_close_entire_project", False):
                failure["requires_close_entire_project"] = True
        return 1, failure
    if result["status"] == "partial":
        return 2, result
    return (1 if result["status"] in {"blocked", "stopped"} else 0), result
